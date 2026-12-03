"""Select movies from Plex library metadata for `plex_movies` channels.

Source keys (all optional):
  library:          Plex library name (default "Movies")
  titles:           explicit picks, "Title (Year)" or "Title"
  genres:           any of these genres
  exclude_genres:   none of these genres
  studios:          any of these studios
  directors:        any of these directors
  year_min/year_max
  content_ratings:  any of these (G, PG, PG-13, R, ...)
  limit:            keep at most this many
  prefer_less_aired: when trimming to `limit`, keep the movies on the fewest other channels
  only_unaired:     keep only movies on no other channel (a "deep cuts" channel)
  order:            "random" (default) or "year"

`titles` and the filters are unioned: explicit titles are always kept, and
filter matches are added when any filter key is present.
"""

import logging
import random
import re
from collections import Counter
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

FILTER_KEYS = ('genres', 'exclude_genres', 'studios', 'directors', 'year_min', 'year_max', 'content_ratings')


def _tags(movie: dict, key: str) -> set:
    return {t['tag'].lower() for t in movie.get(key, [])}


def _norm(title: str) -> str:
    return re.sub(r'[^a-z0-9]+', ' ', title.lower()).strip()


def read_titles_file(f) -> List[str]:
    """Lines of "Title (Year)"; whole-line "# " comments and trailing "  # note" are ignored."""
    out = []
    for line in f:
        line = re.sub(r"\s+#\s.*$", "", line).strip()
        if line and not line.startswith('# '):
            out.append(line)
    return out


def parse_title(entry: str) -> Tuple[str, Optional[int]]:
    m = re.match(r'^(.*?)\s*\((\d{4})\)\s*$', entry)
    return (m.group(1), int(m.group(2))) if m else (entry, None)


def matches_filters(movie: dict, src: Dict[str, Any]) -> bool:
    lower = lambda xs: {x.lower() for x in xs}
    if src.get('genres') and not (_tags(movie, 'Genre') & lower(src['genres'])):
        return False
    if src.get('exclude_genres') and (_tags(movie, 'Genre') & lower(src['exclude_genres'])):
        return False
    if src.get('studios') and (movie.get('studio') or '').lower() not in lower(src['studios']):
        return False
    if src.get('directors') and not (_tags(movie, 'Director') & lower(src['directors'])):
        return False
    year = movie.get('year') or 0
    if src.get('year_min') and year < src['year_min']:
        return False
    if src.get('year_max') and year > src['year_max']:
        return False
    if src.get('content_ratings') and movie.get('contentRating') not in src['content_ratings']:
        return False
    return True


def select_movies(library: List[dict], src: Dict[str, Any], air_counts: Counter) -> Tuple[List[dict], List[str]]:
    """Returns (selected Plex movie dicts, explicit titles that weren't found)."""
    by_title: Dict[str, List[dict]] = {}
    for m in library:
        by_title.setdefault(_norm(m['title']), []).append(m)

    chosen: Dict[str, dict] = {}
    missing = []
    for entry in src.get('titles', []) or []:
        title, year = parse_title(entry)
        cands = by_title.get(_norm(title), [])
        if year:
            cands = [m for m in cands if abs((m.get('year') or 0) - year) <= 1]
        if len(cands) >= 1:
            m = cands[0]
            chosen[m['ratingKey']] = m
        else:
            missing.append(entry)

    if any(src.get(k) for k in FILTER_KEYS) or src.get('only_unaired'):
        for m in library:
            if m.get('duration') and matches_filters(m, src):
                chosen.setdefault(m['ratingKey'], m)

    movies = [m for m in chosen.values() if m.get('duration')]

    if src.get('only_unaired'):
        movies = [m for m in movies if not air_counts.get(m['ratingKey'])]

    limit = src.get('limit')
    if limit and len(movies) > limit:
        random.shuffle(movies)
        if src.get('prefer_less_aired'):
            movies.sort(key=lambda m: air_counts.get(m['ratingKey'], 0))
        movies = movies[:limit]

    if src.get('order') == 'year':
        movies.sort(key=lambda m: (m.get('originallyAvailableAt') or str(m.get('year') or 0)))
    else:
        random.shuffle(movies)
    return movies, missing
