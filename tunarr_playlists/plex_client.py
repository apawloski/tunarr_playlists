"""Plex API client for fetching playlist information."""

import logging
from typing import List, Optional
from plexapi.server import PlexServer
from plexapi.playlist import Playlist
from plexapi.video import Movie

logger = logging.getLogger(__name__)


class PlexClient:
    """Client for interacting with Plex API."""

    def __init__(self, url: str, token: str):
        """Initialize Plex client.

        Args:
            url: Plex server URL
            token: Plex authentication token
        """
        self.url = url
        self.token = token
        self._server: Optional[PlexServer] = None

    @property
    def server_id(self) -> str:
        """Get the Plex server machine identifier.

        Returns:
            Plex server machine identifier (UUID)
        """
        if not self._server:
            raise RuntimeError("Not connected to Plex server. Call connect() first.")
        return self._server.machineIdentifier

    @property
    def server_name(self) -> str:
        """Get the Plex server friendly name.

        Returns:
            Plex server friendly name
        """
        if not self._server:
            raise RuntimeError("Not connected to Plex server. Call connect() first.")
        return self._server.friendlyName

    def connect(self) -> None:
        """Connect to Plex server."""
        try:
            self._server = PlexServer(self.url, self.token)
            logger.info(f"Connected to Plex server: {self._server.friendlyName}")
        except Exception as e:
            logger.error(f"Failed to connect to Plex: {e}")
            raise

    def get_playlist(self, playlist_name: str) -> Optional[Playlist]:
        """Get a playlist by name.

        Args:
            playlist_name: Name of the playlist

        Returns:
            Playlist object or None if not found
        """
        if not self._server:
            raise RuntimeError("Not connected to Plex server. Call connect() first.")

        try:
            playlists = self._server.playlists()
            for playlist in playlists:
                if playlist.title == playlist_name:
                    logger.info(f"Found playlist: {playlist_name} with {len(playlist.items())} items")
                    return playlist

            logger.warning(f"Playlist not found: {playlist_name}")
            return None
        except Exception as e:
            logger.error(f"Error fetching playlist: {e}")
            raise

    def get_playlist_items(self, playlist_name: str) -> List[dict]:
        """Get all items from a playlist with metadata.

        Args:
            playlist_name: Name of the playlist

        Returns:
            List of dictionaries containing item metadata
        """
        playlist = self.get_playlist(playlist_name)
        if not playlist:
            return []

        items = []
        for item in playlist.items():
            item_data = {
                'title': item.title,
                'type': item.type,
                'rating_key': item.ratingKey,
                'key': item.key,
            }

            # Add additional metadata for movies
            if hasattr(item, 'year'):
                item_data['year'] = item.year
            if hasattr(item, 'duration'):
                item_data['duration'] = item.duration
            if hasattr(item, 'guid'):
                item_data['guid'] = item.guid
            if hasattr(item, 'summary'):
                item_data['summary'] = item.summary

            items.append(item_data)

        logger.info(f"Retrieved {len(items)} items from playlist: {playlist_name}")
        return items

    def list_playlists(self) -> List[str]:
        """List all available playlists.

        Returns:
            List of playlist names
        """
        if not self._server:
            raise RuntimeError("Not connected to Plex server. Call connect() first.")

        try:
            playlists = self._server.playlists()
            names = [p.title for p in playlists]
            logger.info(f"Found {len(names)} playlists")
            return names
        except Exception as e:
            logger.error(f"Error listing playlists: {e}")
            raise

    def search_movie(self, title: str, year: Optional[int] = None) -> Optional[dict]:
        """Search for a movie by title and optionally year.

        Args:
            title: Movie title
            year: Optional release year for better matching

        Returns:
            Dictionary with movie metadata or None if not found
        """
        if not self._server:
            raise RuntimeError("Not connected to Plex server. Call connect() first.")

        try:
            # Search for movies
            results = self._server.library.search(title=title, libtype='movie')

            if not results:
                logger.debug(f"Movie not found: {title}")
                return None

            # If year is provided, try to find exact match
            if year:
                for movie in results:
                    if hasattr(movie, 'year') and movie.year == year:
                        logger.info(f"Found movie: {movie.title} ({movie.year})")
                        return self._movie_to_dict(movie)

            # If no year match or year not provided, return first result
            movie = results[0]
            logger.info(f"Found movie: {movie.title}" + (f" ({movie.year})" if hasattr(movie, 'year') else ""))
            return self._movie_to_dict(movie)

        except Exception as e:
            logger.error(f"Error searching for movie '{title}': {e}")
            return None

    def _movie_to_dict(self, movie) -> dict:
        """Convert a Plex movie object to dictionary format.

        Args:
            movie: Plex movie object

        Returns:
            Dictionary with movie metadata
        """
        movie_data = {
            'title': movie.title,
            'type': movie.type,
            'rating_key': movie.ratingKey,
            'key': movie.key,
        }

        if hasattr(movie, 'year'):
            movie_data['year'] = movie.year
        if hasattr(movie, 'duration'):
            movie_data['duration'] = movie.duration
        if hasattr(movie, 'guid'):
            movie_data['guid'] = movie.guid
        if hasattr(movie, 'summary'):
            movie_data['summary'] = movie.summary

        return movie_data

    def get_show_episodes(self, show_titles: List[str], include_specials: bool = False) -> dict:
        """Fetch episodes for each named show from the TV libraries.

        Titles are matched exactly first, then case-insensitively.

        Returns:
            Dict mapping each requested title to a list of episode dicts
            (empty list if the show wasn't found).
        """
        if not self._server:
            raise RuntimeError("Not connected to Plex server. Call connect() first.")

        by_title = {}
        for section in self._server.library.sections():
            if section.type == 'show':
                for show in section.all():
                    by_title.setdefault(show.title, show)
        by_lower = {t.lower(): s for t, s in by_title.items()}

        result = {}
        for title in show_titles:
            show = by_title.get(title) or by_lower.get(title.lower())
            if not show:
                logger.warning(f"Show not found in Plex: {title}")
                result[title] = []
                continue
            episodes = []
            for ep in show.episodes():
                if not include_specials and ep.parentIndex == 0:
                    continue
                if not ep.duration:
                    continue
                item = {
                    'title': ep.title,
                    'type': 'episode',
                    'rating_key': ep.ratingKey,
                    'key': ep.key,
                    'duration': ep.duration,
                    'year': ep.year,
                    'summary': ep.summary or '',
                    'show': show.title,
                }
                if item['year'] is None:
                    del item['year']
                episodes.append(item)
            logger.info(f"Found {len(episodes)} episodes of {show.title}")
            result[title] = episodes
        return result

    def get_library_movies(self, library: str = 'Movies') -> List[dict]:
        """All movies in a library as raw Plex metadata dicts (Genre, Director, studio, year...)."""
        if not self._server:
            raise RuntimeError("Not connected to Plex server. Call connect() first.")
        section = self._server.library.section(library)
        import requests
        resp = requests.get(f"{self.url}/library/sections/{section.key}/all",
                            params={'X-Plex-Token': self.token},
                            headers={'Accept': 'application/json'}, timeout=120)
        resp.raise_for_status()
        return resp.json()['MediaContainer'].get('Metadata', [])
