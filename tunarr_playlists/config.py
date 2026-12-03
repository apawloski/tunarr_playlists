"""Configuration loader for channel definitions."""

import logging
import os
from typing import List, Dict, Any, Optional
import yaml

logger = logging.getLogger(__name__)


class ChannelConfig:
    """Represents a single channel configuration."""

    def __init__(self, data: Dict[str, Any]):
        """Initialize channel config from dictionary.

        Args:
            data: Channel configuration dictionary
        """
        self.name = data.get('name')
        self.number = data.get('number')
        self.source = data.get('source', {})
        self.replace_existing = data.get('replace_existing', True)
        self.randomize = data.get('randomize', True)

        # Validate required fields
        if not self.name:
            raise ValueError("Channel 'name' is required")
        if not self.number:
            raise ValueError("Channel 'number' is required")
        if not self.source:
            raise ValueError("Channel 'source' is required")

        # Validate source type
        source_type = self.source.get('type')
        if source_type not in ['plex_playlist', 'letterboxd', 'movie_list', 'llm_theme', 'plex_shows', 'plex_movies']:
            raise ValueError(f"Invalid source type: {source_type}. Must be 'plex_playlist', 'letterboxd', 'movie_list', 'llm_theme', 'plex_shows', or 'plex_movies'")

        # Validate source-specific fields
        if source_type == 'plex_playlist':
            if not self.source.get('playlist_name'):
                raise ValueError("'playlist_name' is required for plex_playlist source type")
        elif source_type == 'letterboxd':
            if not self.source.get('url'):
                raise ValueError("'url' is required for letterboxd source type")
        elif source_type == 'movie_list':
            if not self.source.get('file_path'):
                raise ValueError("'file_path' is required for movie_list source type")
        elif source_type == 'llm_theme':
            if not self.source.get('theme'):
                raise ValueError("'theme' is required for llm_theme source type")
        elif source_type == 'plex_shows':
            if not self.source.get('shows'):
                raise ValueError("'shows' (a list of Plex show titles) is required for plex_shows source type")

    @property
    def source_type(self) -> str:
        """Get the source type."""
        return self.source.get('type')

    @property
    def is_plex_playlist(self) -> bool:
        """Check if this is a Plex playlist source."""
        return self.source_type == 'plex_playlist'

    @property
    def is_letterboxd(self) -> bool:
        """Check if this is a Letterboxd source."""
        return self.source_type == 'letterboxd'

    @property
    def is_movie_list(self) -> bool:
        """Check if this is a movie list file source."""
        return self.source_type == 'movie_list'

    @property
    def playlist_name(self) -> Optional[str]:
        """Get Plex playlist name (if applicable)."""
        return self.source.get('playlist_name')

    @property
    def letterboxd_url(self) -> Optional[str]:
        """Get Letterboxd URL (if applicable)."""
        return self.source.get('url')

    @property
    def file_path(self) -> Optional[str]:
        """Get movie list file path (if applicable)."""
        return self.source.get('file_path')

    @property
    def is_llm_theme(self) -> bool:
        """Check if this is an LLM theme source."""
        return self.source_type == 'llm_theme'

    @property
    def llm_theme(self) -> Optional[str]:
        """Get LLM theme description (if applicable)."""
        return self.source.get('theme')

    @property
    def llm_count(self) -> int:
        """Get LLM movie count (default 50)."""
        return self.source.get('count', 50)

    @property
    def llm_filters(self) -> Optional[Dict[str, Any]]:
        """Get LLM filters (if applicable)."""
        return self.source.get('filters')

    @property
    def is_plex_movies(self) -> bool:
        """Check if this is a Plex-metadata movie source."""
        return self.source_type == 'plex_movies'

    @property
    def is_plex_shows(self) -> bool:
        """Check if this is a list-of-TV-shows source."""
        return self.source_type == 'plex_shows'

    @property
    def shows(self) -> List[str]:
        """Plex show titles (if applicable)."""
        return self.source.get('shows', [])

    @property
    def max_per_show(self) -> Optional[int]:
        """Cap on episodes taken from any one show, so long-running shows don't swamp the channel."""
        return self.source.get('max_per_show', 150)

    @property
    def include_specials(self) -> bool:
        """Whether to include season 0 (specials)."""
        return self.source.get('include_specials', False)

    def __repr__(self) -> str:
        """String representation."""
        return f"ChannelConfig(name={self.name}, number={self.number}, source_type={self.source_type})"


class ConfigLoader:
    """Loads and parses channel configuration from YAML file."""

    def __init__(self, config_path: str):
        """Initialize config loader.

        Args:
            config_path: Path to YAML configuration file
        """
        self.config_path = config_path

    def load_channels(self) -> List[ChannelConfig]:
        """Load all channel configurations from file.

        Returns:
            List of ChannelConfig objects

        Raises:
            FileNotFoundError: If config file doesn't exist
            ValueError: If config is invalid
        """
        if not os.path.exists(self.config_path):
            raise FileNotFoundError(f"Configuration file not found: {self.config_path}")

        try:
            with open(self.config_path, 'r') as f:
                data = yaml.safe_load(f)
        except yaml.YAMLError as e:
            raise ValueError(f"Invalid YAML in configuration file: {e}")

        if not data:
            raise ValueError("Configuration file is empty")

        channels_data = data.get('channels', [])
        if not channels_data:
            raise ValueError("No channels defined in configuration file")

        channels = []
        for i, channel_data in enumerate(channels_data):
            try:
                channel = ChannelConfig(channel_data)
                channels.append(channel)
                logger.debug(f"Loaded channel config: {channel}")
            except ValueError as e:
                logger.error(f"Invalid channel configuration at index {i}: {e}")
                raise

        logger.info(f"Loaded {len(channels)} channel configurations from {self.config_path}")
        return channels
