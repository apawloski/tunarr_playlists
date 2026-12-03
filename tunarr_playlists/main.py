"""Main script to sync Plex playlists to Tunarr channels."""

import os
import sys
import logging
import random
from typing import List, Dict, Any
from dotenv import load_dotenv
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from .plex_client import PlexClient
from .tunarr_client import TunarrClient
from .letterboxd_client import LetterboxdClient
from .llm_client import LlmThemeClient
from .config import ConfigLoader, ChannelConfig
from .movie_filter import select_movies
from collections import Counter
import time

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)


def read_movie_list_file(file_path: str, config_dir: str) -> List[str]:
    """Read movie names from a file and deduplicate.

    Args:
        file_path: Path to the movie list file (can be relative or absolute)
        config_dir: Directory containing the config file (for resolving relative paths)

    Returns:
        List of unique movie titles

    Raises:
        FileNotFoundError: If the file doesn't exist
    """
    # Resolve file path (support both absolute and relative paths)
    if os.path.isabs(file_path):
        resolved_path = file_path
    else:
        resolved_path = os.path.join(config_dir, file_path)

    if not os.path.exists(resolved_path):
        raise FileNotFoundError(f"Movie list file not found: {resolved_path}")

    logger.info(f"Reading movie list from: {resolved_path}")

    # Read file and process lines
    with open(resolved_path, 'r', encoding='utf-8') as f:
        lines = f.readlines()

    # Strip whitespace, filter empty lines
    movie_titles = [line.strip() for line in lines if line.strip()]

    # Deduplicate while preserving order
    unique_movies = list(dict.fromkeys(movie_titles))

    duplicates_removed = len(movie_titles) - len(unique_movies)
    if duplicates_removed > 0:
        logger.info(f"Removed {duplicates_removed} duplicate(s) from movie list")

    logger.info(f"Loaded {len(unique_movies)} unique movie(s) from file")
    return unique_movies


def convert_plex_to_tunarr_programs(
    plex_items: List[Dict[str, Any]],
    media_source_id: str,
    server_name: str
) -> List[Dict[str, Any]]:
    """Convert Plex playlist items to Tunarr program format.

    Args:
        plex_items: List of Plex item dictionaries
        media_source_id: Tunarr media source ID for the Plex server
        server_name: Plex server friendly name

    Returns:
        List of Tunarr program dictionaries
    """
    programs = []

    for item in plex_items:
        rating_key = str(item.get('rating_key', ''))

        # Determine subtype based on Plex type
        item_type = item.get('type', 'movie')
        if item_type == 'episode':
            subtype = 'episode'
        elif item_type == 'track':
            subtype = 'track'
        else:
            subtype = 'movie'

        # Generate uniqueId in the format required by Tunarr: sourceType|sourceId|externalKey
        program_id = f"plex|{media_source_id}|{rating_key}"

        # Build Tunarr program object with all required fields
        program = {
            'type': 'content',
            'persisted': False,
            'id': program_id,
            'uniqueId': program_id,
            'title': item.get('title', 'Unknown'),
            'duration': item.get('duration', 0),
            'subtype': subtype,
            'externalSourceType': 'plex',
            'externalSourceName': server_name,
            'externalSourceId': media_source_id,
            'externalKey': rating_key,
            'externalIds': [
                {
                    'type': 'multi',
                    'source': 'plex',
                    'sourceId': server_name,
                    'id': rating_key
                }
            ]
        }

        # Add optional fields
        if 'year' in item:
            program['year'] = item['year']
        if 'summary' in item:
            program['summary'] = item['summary']

        programs.append(program)

    logger.info(f"Converted {len(programs)} Plex items to Tunarr program format")
    return programs


def sync_playlist_to_channel(
    plex_client: PlexClient,
    tunarr_client: TunarrClient,
    playlist_name: str,
    channel_name: str,
    channel_number: int,
    replace_existing: bool = True,
    randomize: bool = True
) -> None:
    """Sync a Plex playlist to a Tunarr channel.

    Args:
        plex_client: Connected Plex client
        tunarr_client: Tunarr client instance
        playlist_name: Name of Plex playlist
        channel_name: Name for Tunarr channel
        channel_number: Channel number to use
        replace_existing: Whether to replace existing programming
        randomize: Whether to randomize the order of programs
    """
    logger.info(f"Starting sync: '{playlist_name}' -> '{channel_name}' (#{channel_number})")

    # Get playlist items from Plex
    logger.info(f"Fetching Plex playlist: {playlist_name}")
    plex_items = plex_client.get_playlist_items(playlist_name)

    if not plex_items:
        logger.error(f"No items found in playlist: {playlist_name}")
        return

    logger.info(f"Found {len(plex_items)} items in Plex playlist")

    # Check if channel exists by number (primary identifier)
    channel = tunarr_client.get_channel_by_number(channel_number)

    if not channel:
        # Create new channel
        logger.info(f"Creating new channel: {channel_name} (#{channel_number})")
        channel = tunarr_client.create_channel(
            name=channel_name,
            number=channel_number
        )
    else:
        logger.info(f"Channel #{channel_number} exists: {channel.get('name')} (ID: {channel.get('id')})")

        # Update channel name if it has changed
        if channel.get('name') != channel_name:
            logger.info(f"Updating channel name: '{channel.get('name')}' -> '{channel_name}'")
            tunarr_client.update_channel(channel['id'], name=channel_name)
            channel['name'] = channel_name

    # Get Tunarr media source ID for this Plex server
    media_source_id = tunarr_client.get_plex_media_source_id(plex_client.server_name)
    if not media_source_id:
        logger.error(f"Plex server '{plex_client.server_name}' not configured in Tunarr. Please add it first.")
        return

    # Convert Plex items to Tunarr programs
    programs = convert_plex_to_tunarr_programs(plex_items, media_source_id, plex_client.server_name)

    # Randomize if requested
    if randomize:
        logger.info("Randomizing program order")
        random.shuffle(programs)

    # Add programs to channel (append=False replaces existing programming)
    logger.info(f"Adding {len(programs)} programs to channel")
    tunarr_client.add_programs_to_channel(channel['id'], programs)

    logger.info("✓ Sync completed successfully!")
    logger.info(f"  Channel: {channel_name} (#{channel_number})")
    logger.info(f"  Programs: {len(programs)}")


def sync_letterboxd_to_channel(
    plex_client: PlexClient,
    tunarr_client: TunarrClient,
    letterboxd_url: str,
    channel_name: str,
    channel_number: int,
    replace_existing: bool = True,
    randomize: bool = True
) -> None:
    """Sync a Letterboxd list to a Tunarr channel.

    Args:
        plex_client: Connected Plex client
        tunarr_client: Tunarr client instance
        letterboxd_url: URL of Letterboxd list
        channel_name: Name for Tunarr channel
        channel_number: Channel number to use
        replace_existing: Whether to replace existing programming
        randomize: Whether to randomize the order of programs
    """
    logger.info(f"Starting Letterboxd sync: {letterboxd_url} -> '{channel_name}' (#{channel_number})")

    # Fetch movies from Letterboxd
    letterboxd_client = LetterboxdClient()
    logger.info(f"Fetching Letterboxd list: {letterboxd_url}")
    letterboxd_movies = letterboxd_client.get_list_movies(letterboxd_url)

    if not letterboxd_movies:
        logger.error(f"No movies found in Letterboxd list: {letterboxd_url}")
        return

    logger.info(f"Found {len(letterboxd_movies)} movies in Letterboxd list")

    # Search for each movie in Plex (parallelized for speed)
    plex_items = []
    not_found = []

    def search_single_movie(movie):
        """Helper function to search for a single movie."""
        title = movie['title']
        year = movie.get('year')
        plex_movie = plex_client.search_movie(title, year)
        return (movie, plex_movie)

    logger.info(f"Searching Plex library for {len(letterboxd_movies)} movies (parallelized)...")

    # Use ThreadPoolExecutor to parallelize searches (max 10 concurrent requests)
    with ThreadPoolExecutor(max_workers=10) as executor:
        # Submit all search tasks
        future_to_movie = {executor.submit(search_single_movie, movie): movie for movie in letterboxd_movies}

        # Process results as they complete
        for future in as_completed(future_to_movie):
            movie, plex_movie = future.result()
            title = movie['title']
            year = movie.get('year')

            if plex_movie:
                plex_items.append(plex_movie)
                logger.debug(f"Found: {title}" + (f" ({year})" if year else ""))
            else:
                not_found.append(f"{title}" + (f" ({year})" if year else ""))

    logger.info(f"Found {len(plex_items)} / {len(letterboxd_movies)} movies in Plex")

    if not_found:
        logger.warning(f"Could not find {len(not_found)} movies in Plex:")
        for title in not_found[:10]:  # Show first 10
            logger.warning(f"  - {title}")
        if len(not_found) > 10:
            logger.warning(f"  ... and {len(not_found) - 10} more")

    if not plex_items:
        logger.error("No movies from Letterboxd list were found in Plex")
        return

    # Check if channel exists by number (primary identifier)
    channel = tunarr_client.get_channel_by_number(channel_number)

    if not channel:
        # Create new channel
        logger.info(f"Creating new channel: {channel_name} (#{channel_number})")
        channel = tunarr_client.create_channel(
            name=channel_name,
            number=channel_number
        )
    else:
        logger.info(f"Channel #{channel_number} exists: {channel.get('name')} (ID: {channel.get('id')})")

        # Update channel name if it has changed
        if channel.get('name') != channel_name:
            logger.info(f"Updating channel name: '{channel.get('name')}' -> '{channel_name}'")
            tunarr_client.update_channel(channel['id'], name=channel_name)
            channel['name'] = channel_name

    # Get Tunarr media source ID for this Plex server
    media_source_id = tunarr_client.get_plex_media_source_id(plex_client.server_name)
    if not media_source_id:
        logger.error(f"Plex server '{plex_client.server_name}' not configured in Tunarr. Please add it first.")
        return

    # Convert Plex items to Tunarr programs
    programs = convert_plex_to_tunarr_programs(plex_items, media_source_id, plex_client.server_name)

    # Randomize if requested
    if randomize:
        logger.info("Randomizing program order")
        random.shuffle(programs)

    # Add programs to channel (append=False replaces existing programming)
    logger.info(f"Adding {len(programs)} programs to channel")
    tunarr_client.add_programs_to_channel(channel['id'], programs)

    logger.info("✓ Sync completed successfully!")
    logger.info(f"  Channel: {channel_name} (#{channel_number})")
    logger.info(f"  Programs: {len(programs)}")
    logger.info(f"  Movies from Letterboxd: {len(letterboxd_movies)}")
    logger.info(f"  Movies found in Plex: {len(plex_items)}")
    logger.info(f"  Movies not found: {len(not_found)}")


def sync_movie_list_to_channel(
    plex_client: PlexClient,
    tunarr_client: TunarrClient,
    file_path: str,
    config_dir: str,
    channel_name: str,
    channel_number: int,
    replace_existing: bool = True,
    randomize: bool = True
) -> None:
    """Sync a movie list file to a Tunarr channel.

    Args:
        plex_client: Connected Plex client
        tunarr_client: Tunarr client instance
        file_path: Path to movie list file
        config_dir: Directory containing config file
        channel_name: Name for Tunarr channel
        channel_number: Channel number to use
        replace_existing: Whether to replace existing programming
        randomize: Whether to randomize the order of programs
    """
    logger.info(f"Starting movie list sync: {file_path} -> '{channel_name}' (#{channel_number})")

    # Read movie list from file
    try:
        movie_titles = read_movie_list_file(file_path, config_dir)
    except FileNotFoundError as e:
        logger.error(str(e))
        return

    if not movie_titles:
        logger.error(f"No movies found in file: {file_path}")
        return

    # Convert to consistent format (list of dicts with 'title' key)
    movies = [{'title': title} for title in movie_titles]

    # Search for each movie in Plex (parallelized for speed)
    plex_items = []
    not_found = []

    def search_single_movie(movie):
        """Helper function to search for a single movie."""
        title = movie['title']
        plex_movie = plex_client.search_movie(title)
        return (movie, plex_movie)

    logger.info(f"Searching Plex library for {len(movies)} movies (parallelized)...")

    # Use ThreadPoolExecutor to parallelize searches (max 10 concurrent requests)
    with ThreadPoolExecutor(max_workers=10) as executor:
        # Submit all search tasks
        future_to_movie = {executor.submit(search_single_movie, movie): movie for movie in movies}

        # Process results as they complete
        for future in as_completed(future_to_movie):
            movie, plex_movie = future.result()
            title = movie['title']

            if plex_movie:
                plex_items.append(plex_movie)
                logger.debug(f"Found: {title}")
            else:
                not_found.append(title)

    logger.info(f"Found {len(plex_items)} / {len(movies)} movies in Plex")

    if not_found:
        logger.warning(f"Could not find {len(not_found)} movies in Plex:")
        for title in not_found[:10]:  # Show first 10
            logger.warning(f"  - {title}")
        if len(not_found) > 10:
            logger.warning(f"  ... and {len(not_found) - 10} more")

    if not plex_items:
        logger.error("No movies from list were found in Plex")
        return

    # Check if channel exists by number (primary identifier)
    channel = tunarr_client.get_channel_by_number(channel_number)

    if not channel:
        # Create new channel
        logger.info(f"Creating new channel: {channel_name} (#{channel_number})")
        channel = tunarr_client.create_channel(
            name=channel_name,
            number=channel_number
        )
    else:
        logger.info(f"Channel #{channel_number} exists: {channel.get('name')} (ID: {channel.get('id')})")

        # Update channel name if it has changed
        if channel.get('name') != channel_name:
            logger.info(f"Updating channel name: '{channel.get('name')}' -> '{channel_name}'")
            tunarr_client.update_channel(channel['id'], name=channel_name)
            channel['name'] = channel_name

    # Get Tunarr media source ID for this Plex server
    media_source_id = tunarr_client.get_plex_media_source_id(plex_client.server_name)
    if not media_source_id:
        logger.error(f"Plex server '{plex_client.server_name}' not configured in Tunarr. Please add it first.")
        return

    # Convert Plex items to Tunarr programs
    programs = convert_plex_to_tunarr_programs(plex_items, media_source_id, plex_client.server_name)

    # Randomize if requested
    if randomize:
        logger.info("Randomizing program order")
        random.shuffle(programs)

    # Add programs to channel (append=False replaces existing programming)
    logger.info(f"Adding {len(programs)} programs to channel")
    tunarr_client.add_programs_to_channel(channel['id'], programs)

    logger.info("✓ Sync completed successfully!")
    logger.info(f"  Channel: {channel_name} (#{channel_number})")
    logger.info(f"  Programs: {len(programs)}")
    logger.info(f"  Movies in list: {len(movies)}")
    logger.info(f"  Movies found in Plex: {len(plex_items)}")
    logger.info(f"  Movies not found: {len(not_found)}")


def sync_llm_theme_to_channel(
    plex_client: PlexClient,
    tunarr_client: TunarrClient,
    theme: str,
    count: int,
    filters: Any,
    anthropic_api_key: str,
    channel_name: str,
    channel_number: int,
    replace_existing: bool = True,
    randomize: bool = True
) -> None:
    """Sync an LLM-generated themed movie list to a Tunarr channel.

    Args:
        plex_client: Connected Plex client
        tunarr_client: Tunarr client instance
        theme: Theme description for movie generation
        count: Number of movies to generate
        filters: Optional filters (year_min, year_max, min_rating)
        anthropic_api_key: Anthropic API key
        channel_name: Name for Tunarr channel
        channel_number: Channel number to use
        replace_existing: Whether to replace existing programming
        randomize: Whether to randomize the order of programs
    """
    logger.info(f"Starting LLM theme sync: '{theme}' -> '{channel_name}' (#{channel_number})")

    # Generate movie list from LLM
    llm_client = LlmThemeClient(anthropic_api_key)
    movies = llm_client.generate_movie_list(theme, count, filters)

    if not movies:
        logger.error(f"No movies generated for theme: {theme}")
        return

    logger.info(f"LLM generated {len(movies)} movie suggestions")

    # Search for each movie in Plex (parallelized for speed)
    plex_items = []
    not_found = []

    def search_single_movie(movie):
        """Helper function to search for a single movie."""
        title = movie['title']
        year = movie.get('year')
        plex_movie = plex_client.search_movie(title, year)
        return (movie, plex_movie)

    logger.info(f"Searching Plex library for {len(movies)} movies (parallelized)...")

    # Use ThreadPoolExecutor to parallelize searches (max 10 concurrent requests)
    with ThreadPoolExecutor(max_workers=10) as executor:
        future_to_movie = {executor.submit(search_single_movie, movie): movie for movie in movies}

        for future in as_completed(future_to_movie):
            movie, plex_movie = future.result()
            title = movie['title']
            year = movie.get('year')

            if plex_movie:
                plex_items.append(plex_movie)
                logger.debug(f"Found: {title}" + (f" ({year})" if year else ""))
            else:
                not_found.append(f"{title}" + (f" ({year})" if year else ""))

    logger.info(f"Found {len(plex_items)} / {len(movies)} movies in Plex")

    if not_found:
        logger.warning(f"Could not find {len(not_found)} movies in Plex:")
        for title in not_found[:10]:
            logger.warning(f"  - {title}")
        if len(not_found) > 10:
            logger.warning(f"  ... and {len(not_found) - 10} more")

    if not plex_items:
        logger.error("No movies from LLM theme were found in Plex")
        return

    # Check if channel exists by number (primary identifier)
    channel = tunarr_client.get_channel_by_number(channel_number)

    if not channel:
        logger.info(f"Creating new channel: {channel_name} (#{channel_number})")
        channel = tunarr_client.create_channel(
            name=channel_name,
            number=channel_number
        )
    else:
        logger.info(f"Channel #{channel_number} exists: {channel.get('name')} (ID: {channel.get('id')})")

        if channel.get('name') != channel_name:
            logger.info(f"Updating channel name: '{channel.get('name')}' -> '{channel_name}'")
            tunarr_client.update_channel(channel['id'], name=channel_name)
            channel['name'] = channel_name

    # Get Tunarr media source ID for this Plex server
    media_source_id = tunarr_client.get_plex_media_source_id(plex_client.server_name)
    if not media_source_id:
        logger.error(f"Plex server '{plex_client.server_name}' not configured in Tunarr. Please add it first.")
        return

    # Convert Plex items to Tunarr programs
    programs = convert_plex_to_tunarr_programs(plex_items, media_source_id, plex_client.server_name)

    # Randomize if requested
    if randomize:
        logger.info("Randomizing program order")
        random.shuffle(programs)

    # Add programs to channel (append=False replaces existing programming)
    logger.info(f"Adding {len(programs)} programs to channel")
    tunarr_client.add_programs_to_channel(channel['id'], programs)

    logger.info("✓ Sync completed successfully!")
    logger.info(f"  Channel: {channel_name} (#{channel_number})")
    logger.info(f"  Theme: {theme}")
    logger.info(f"  Programs: {len(programs)}")
    logger.info(f"  Movies suggested by LLM: {len(movies)}")
    logger.info(f"  Movies found in Plex: {len(plex_items)}")
    logger.info(f"  Movies not found: {len(not_found)}")


def sync_shows_to_channel(
    plex_client: PlexClient,
    tunarr_client: TunarrClient,
    shows: List[str],
    channel_name: str,
    channel_number: int,
    max_per_show: int = 150,
    include_specials: bool = False,
    randomize: bool = True
) -> None:
    """Build a TV channel from a list of Plex shows.

    Each show contributes at most `max_per_show` randomly chosen episodes so a
    long-running show (The Simpsons, Sesame Street) doesn't drown out the rest.
    """
    logger.info(f"Starting shows sync: {len(shows)} shows -> '{channel_name}' (#{channel_number})")

    episodes_by_show = plex_client.get_show_episodes(shows, include_specials=include_specials)
    missing = [t for t, eps in episodes_by_show.items() if not eps]

    plex_items = []
    for title, eps in episodes_by_show.items():
        if max_per_show and len(eps) > max_per_show:
            eps = random.sample(eps, max_per_show)
            logger.info(f"  {title}: capped to {max_per_show} episodes")
        plex_items.extend(eps)

    if not plex_items:
        logger.error(f"No episodes found for any show on channel {channel_name}")
        return

    channel = tunarr_client.get_channel_by_number(channel_number)
    if not channel:
        logger.info(f"Creating new channel: {channel_name} (#{channel_number})")
        channel = tunarr_client.create_channel(name=channel_name, number=channel_number)
    else:
        logger.info(f"Channel #{channel_number} exists: {channel.get('name')} (ID: {channel.get('id')})")
        if channel.get('name') != channel_name:
            logger.info(f"Updating channel name: '{channel.get('name')}' -> '{channel_name}'")
            tunarr_client.update_channel(channel['id'], name=channel_name)

    media_source_id = tunarr_client.get_plex_media_source_id(plex_client.server_name)
    if not media_source_id:
        logger.error(f"Plex server '{plex_client.server_name}' not configured in Tunarr. Please add it first.")
        return

    programs = convert_plex_to_tunarr_programs(plex_items, media_source_id, plex_client.server_name)
    if randomize:
        random.shuffle(programs)

    tunarr_client.add_programs_to_channel(channel['id'], programs)

    logger.info("✓ Sync completed successfully!")
    logger.info(f"  Channel: {channel_name} (#{channel_number})")
    logger.info(f"  Programs: {len(programs)}")
    if missing:
        logger.warning(f"  Shows not found in Plex: {', '.join(missing)}")


class AirCounts:
    """How many channels each Plex item currently airs on, kept current during a run."""

    def __init__(self, tunarr_client: TunarrClient):
        self.per_channel: Dict[int, set] = {}
        for ch in tunarr_client.get_channels():
            data = tunarr_client._request('GET', f"/channels/{ch['id']}/programming").json()
            keys = set()
            for item in data.get('lineup', []):
                prog = data['programs'].get(item.get('id'), {})
                prog = prog.get('program') or prog
                if prog.get('externalId'):
                    keys.add(str(prog['externalId']))
            self.per_channel[ch['number']] = keys
        logger.info(f"Loaded air counts from {len(self.per_channel)} channels")

    def excluding(self, number: int) -> Counter:
        counts = Counter()
        for n, keys in self.per_channel.items():
            if n != number:
                counts.update(keys)
        return counts

    def set_channel(self, number: int, keys) -> None:
        self.per_channel[number] = set(str(k) for k in keys)


_library_cache: Dict[str, list] = {}
_air_counts: Dict[str, AirCounts] = {}


def sync_movies_to_channel(
    plex_client: PlexClient,
    tunarr_client: TunarrClient,
    source: Dict[str, Any],
    channel_name: str,
    channel_number: int,
    config_dir: str,
) -> None:
    """Build a movie channel from Plex metadata filters and/or explicit titles."""
    library_name = source.get('library', 'Movies')
    if library_name not in _library_cache:
        _library_cache[library_name] = plex_client.get_library_movies(library_name)
    if 'counts' not in _air_counts:
        _air_counts['counts'] = AirCounts(tunarr_client)
    air = _air_counts['counts']

    src = dict(source)
    if src.get('titles_file'):
        path = src['titles_file']
        path = path if os.path.isabs(path) else os.path.join(config_dir, path)
        with open(path, encoding='utf-8') as f:
            src['titles'] = list(src.get('titles', [])) + [l.strip() for l in f if l.strip() and not l.startswith('#')]

    movies, missing = select_movies(_library_cache[library_name], src, air.excluding(channel_number))
    if missing:
        logger.info(f"{len(missing)} listed title(s) not in Plex: {', '.join(missing[:10])}{' ...' if len(missing) > 10 else ''}")
    if not movies:
        logger.error(f"No movies matched for channel {channel_name}")
        return

    channel = tunarr_client.get_channel_by_number(channel_number)
    if not channel:
        logger.info(f"Creating new channel: {channel_name} (#{channel_number})")
        channel = tunarr_client.create_channel(name=channel_name, number=channel_number)
    elif channel.get('name') != channel_name:
        logger.info(f"Updating channel name: '{channel.get('name')}' -> '{channel_name}'")
        tunarr_client.update_channel(channel['id'], name=channel_name)

    media_source_id = tunarr_client.get_plex_media_source_id(plex_client.server_name)
    if not media_source_id:
        logger.error(f"Plex server '{plex_client.server_name}' not configured in Tunarr.")
        return

    items = [{'title': m['title'], 'type': 'movie', 'rating_key': m['ratingKey'],
              'duration': m['duration'], **({'year': m['year']} if m.get('year') else {})}
             for m in movies]
    programs = convert_plex_to_tunarr_programs(items, media_source_id, plex_client.server_name)
    tunarr_client.add_programs_to_channel(channel['id'], programs)
    air.set_channel(channel_number, [m['ratingKey'] for m in movies])

    hours = sum(m['duration'] for m in movies) / 3.6e6
    logger.info(f"✓ {channel_name} (#{channel_number}): {len(movies)} movies, {hours:.0f}h loop")
    time.sleep(2)  # let Tunarr finish rebuilding guide data before the next write


def process_channel(
    plex_client: PlexClient,
    tunarr_client: TunarrClient,
    channel_config: ChannelConfig,
    config_dir: str
) -> bool:
    """Process a single channel configuration.

    Args:
        plex_client: Connected Plex client
        tunarr_client: Tunarr client instance
        channel_config: Channel configuration
        config_dir: Directory containing config file

    Returns:
        True if successful, False otherwise
    """
    try:
        logger.info("=" * 80)
        logger.info(f"Processing channel: {channel_config.name} (#{channel_config.number})")
        logger.info("=" * 80)

        if channel_config.is_plex_playlist:
            sync_playlist_to_channel(
                plex_client=plex_client,
                tunarr_client=tunarr_client,
                playlist_name=channel_config.playlist_name,
                channel_name=channel_config.name,
                channel_number=channel_config.number,
                replace_existing=channel_config.replace_existing,
                randomize=channel_config.randomize
            )
        elif channel_config.is_letterboxd:
            sync_letterboxd_to_channel(
                plex_client=plex_client,
                tunarr_client=tunarr_client,
                letterboxd_url=channel_config.letterboxd_url,
                channel_name=channel_config.name,
                channel_number=channel_config.number,
                replace_existing=channel_config.replace_existing,
                randomize=channel_config.randomize
            )
        elif channel_config.is_movie_list:
            sync_movie_list_to_channel(
                plex_client=plex_client,
                tunarr_client=tunarr_client,
                file_path=channel_config.file_path,
                config_dir=config_dir,
                channel_name=channel_config.name,
                channel_number=channel_config.number,
                replace_existing=channel_config.replace_existing,
                randomize=channel_config.randomize
            )
        elif channel_config.is_plex_movies:
            sync_movies_to_channel(
                plex_client=plex_client,
                tunarr_client=tunarr_client,
                source=channel_config.source,
                channel_name=channel_config.name,
                channel_number=channel_config.number,
                config_dir=config_dir,
            )
        elif channel_config.is_plex_shows:
            sync_shows_to_channel(
                plex_client=plex_client,
                tunarr_client=tunarr_client,
                shows=channel_config.shows,
                channel_name=channel_config.name,
                channel_number=channel_config.number,
                max_per_show=channel_config.max_per_show,
                include_specials=channel_config.include_specials,
                randomize=channel_config.randomize
            )
        elif channel_config.is_llm_theme:
            anthropic_api_key = os.getenv('ANTHROPIC_API_KEY')
            if not anthropic_api_key:
                logger.error("ANTHROPIC_API_KEY environment variable is required for llm_theme source type")
                return False
            sync_llm_theme_to_channel(
                plex_client=plex_client,
                tunarr_client=tunarr_client,
                theme=channel_config.llm_theme,
                count=channel_config.llm_count,
                filters=channel_config.llm_filters,
                anthropic_api_key=anthropic_api_key,
                channel_name=channel_config.name,
                channel_number=channel_config.number,
                replace_existing=channel_config.replace_existing,
                randomize=channel_config.randomize
            )

        return True

    except Exception as e:
        logger.error(f"Failed to process channel '{channel_config.name}': {e}", exc_info=True)
        return False


def main():
    """Main entry point."""
    import argparse
    parser = argparse.ArgumentParser(description="Sync channels.yaml into Tunarr")
    parser.add_argument('--only', help="Comma-separated channel numbers to sync (default: all)")
    args = parser.parse_args()

    # Load environment variables
    load_dotenv()

    # Get common configuration
    plex_url = os.getenv('PLEX_URL')
    plex_token = os.getenv('PLEX_TOKEN')
    tunarr_url = os.getenv('TUNARR_URL')
    tunarr_api_key = os.getenv('TUNARR_API_KEY')
    channels_config_path = os.getenv('CHANNELS_CONFIG', 'channels.yaml')

    # Validate common configuration
    if not all([plex_url, plex_token, tunarr_url]):
        logger.error("Missing required environment variables. Check your .env file.")
        logger.error("Required: PLEX_URL, PLEX_TOKEN, TUNARR_URL")
        sys.exit(1)

    try:
        # Load channel configurations
        logger.info(f"Loading channel configurations from: {channels_config_path}")
        config_loader = ConfigLoader(channels_config_path)
        channels = config_loader.load_channels()

        # Get config directory for resolving relative file paths
        config_dir = os.path.dirname(os.path.abspath(channels_config_path))

        if args.only:
            wanted = {int(n) for n in args.only.split(',') if n.strip()}
            channels = [c for c in channels if c.number in wanted]
            unknown = wanted - {c.number for c in channels}
            if unknown:
                logger.error(f"Channel number(s) not in config: {sorted(unknown)}")
                sys.exit(1)

        logger.info(f"Found {len(channels)} channel(s) to process")

    except FileNotFoundError as e:
        logger.error(str(e))
        logger.error("Please create a channels.yaml file. See channels.yaml.example for reference.")
        sys.exit(1)
    except ValueError as e:
        logger.error(f"Configuration error: {e}")
        sys.exit(1)

    try:
        # Initialize clients
        logger.info("Initializing Plex client...")
        plex_client = PlexClient(plex_url, plex_token)
        plex_client.connect()

        logger.info("Initializing Tunarr client...")
        tunarr_client = TunarrClient(tunarr_url, tunarr_api_key)

        # Process all channels
        results = []
        for channel in channels:
            success = process_channel(plex_client, tunarr_client, channel, config_dir)
            results.append((channel.name, success))

        # Print summary
        logger.info("")
        logger.info("=" * 80)
        logger.info("SYNC SUMMARY")
        logger.info("=" * 80)

        successful = sum(1 for _, success in results if success)
        failed = len(results) - successful

        for channel_name, success in results:
            status = "✓ SUCCESS" if success else "✗ FAILED"
            logger.info(f"{status}: {channel_name}")

        logger.info("")
        logger.info(f"Total channels: {len(results)}")
        logger.info(f"Successful: {successful}")
        logger.info(f"Failed: {failed}")

        if failed > 0:
            sys.exit(1)

    except KeyboardInterrupt:
        logger.info("\nSync cancelled by user")
        sys.exit(0)
    except Exception as e:
        logger.error(f"Sync failed: {e}", exc_info=True)
        sys.exit(1)


if __name__ == '__main__':
    main()
