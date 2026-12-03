"""Burn English subtitles into foreign-language films on every Tunarr channel they air on.

Plex Live TV can't turn on subtitles for a Tunarr stream, so they have to be burned
into the video. This keeps that working for the films listed in content/world.txt:

1. Builds one Tunarr stream-selection profile. It has one rule per original language
   ("if this is one of these films, play the <lang> audio track and burn English
   subtitles") and a final catch-all rule (English audio, no subtitles), which matches
   Tunarr's behavior without a profile.
2. Links that profile to every channel whose lineup contains a listed film and turns
   subtitles on for those channels. Tunarr 1.3.8 reads a channel's profile from the
   database but has no API to set it, so the link is written to SQLite inside the
   container. Tunarr's own channel saves never touch that column.
3. Pre-extracts the English text subtitles those films need into Tunarr's subtitle cache.
   Embedded text subtitles must be extracted before Tunarr can burn them, and doing it
   here (one pass per file) avoids turning on Tunarr's hourly extractor for dozens of
   channels.

Safe to re-run; it only changes what is out of date. Usage:
    tunarr-foreign-subs [--dry-run]
"""

import argparse
import collections
import hashlib
import json
import logging
import os
import re
import subprocess
import sys

import requests
from dotenv import load_dotenv

from .movie_filter import parse_title

logger = logging.getLogger(__name__)

PROFILE_NAME = "Foreign films: original audio + English subtitles"
WORLD_FILE = "content/world.txt"
CACHE_DIR = "/config/tunarr/cache/subtitles"
TEXT_CODECS = {"srt", "subrip", "ass", "ssa", "webvtt", "mov_text"}


def load_world(path):
    """[(title, year, lang)] from lines like 'Parasite (2019)  # kor'."""
    films = []
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if not line or line.startswith("# "):
            continue
        m = re.match(r"^(.*?)\s+#\s+([a-z]{3})\s*$", line)
        if not m:
            raise SystemExit(f"{path}: missing '# lang' on line: {line}")
        title, year = parse_title(m.group(1))
        films.append((title, year, m.group(2)))
    return films


def cel_str(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def build_rules(films_by_lang, colliding_titles):
    rules = []
    for lang, titles in sorted(films_by_lang.items()):
        plain = sorted(t for t in titles if t not in colliding_titles)
        shared = sorted(t for t in titles if t in colliding_titles)
        parts = []
        if plain:
            parts.append(f"program.title in [{', '.join(cel_str(t) for t in plain)}]")
        if shared:
            # Same title as an English film in the library: also require the original-language audio.
            parts.append(f"(program.title in [{', '.join(cel_str(t) for t in shared)}] && hasAudioLang({cel_str(lang)}))")
        rules.append({
            "label": f"Foreign film ({lang})",
            "condition": f'program.type == "movie" && ({" || ".join(parts)})',
            "audioAction": {"type": "by_language", "languages": [lang]},
            "subtitleAction": {"type": "by_language", "languages": ["eng"], "filterType": "any",
                               "allowImageBased": True, "allowExternal": True},
        })
    rules.append({
        "label": "Everything else",
        "condition": "true",
        "audioAction": {"type": "by_language", "languages": ["eng"]},
        "subtitleAction": {"type": "disable"},
    })
    return rules


def container_python(code, *args):
    r = subprocess.run(["docker", "exec", "-i", "tunarr", "python3", "-", *args],
                       input=code, capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(r.stderr.strip())
    return r.stdout


SET_PROFILE_SQL = r'''
import json, sqlite3, sys
profile, uuids = sys.argv[1], json.loads(sys.argv[2])
db = sqlite3.connect("/config/tunarr/db.db", timeout=30)
before = dict(db.execute(
    "select uuid, stream_selection_profile_id from channel where uuid in (%s)" % ",".join("?" * len(uuids)), uuids))
db.executemany("update channel set stream_selection_profile_id = ? where uuid = ?", [(profile, u) for u in uuids])
db.commit()
print(json.dumps(before))
'''


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    load_dotenv()
    plex_url, token = os.environ["PLEX_URL"], os.environ["PLEX_TOKEN"]
    tunarr = os.environ["TUNARR_URL"].rstrip("/") + "/api"
    plex = requests.Session()
    plex.headers["Accept"] = "application/json"
    plex.params = {"X-Plex-Token": token}

    films = load_world(WORLD_FILE)

    # Resolve films in Plex; note titles that an English film in the library also uses.
    section = next(d for d in plex.get(f"{plex_url}/library/sections").json()["MediaContainer"]["Directory"]
                   if d["title"] == "Movies")
    library = plex.get(f"{plex_url}/library/sections/{section['key']}/all").json()["MediaContainer"]["Metadata"]
    by_title = collections.defaultdict(list)
    for m in library:
        by_title[m["title"]].append(m)
    resolved, missing = [], []
    for title, year, lang in films:
        cands = [m for m in by_title.get(title, []) if not year or abs((m.get("year") or 0) - year) <= 1]
        (resolved.append((cands[0], lang)) if cands else missing.append(f"{title} ({year})"))
    if missing:
        logger.warning("Not in Plex: %s", ", ".join(missing))
    colliding = {m["title"] for m, _ in resolved if len(by_title[m["title"]]) > 1}

    # 1. Profile
    films_by_lang = collections.defaultdict(list)
    for m, lang in resolved:
        films_by_lang[lang].append(m["title"])
    rules = build_rules(films_by_lang, colliding)
    for r in rules:
        v = requests.post(f"{tunarr}/stream-selection-profiles/validate-expression", json={"expression": r["condition"]})
        if v.status_code != 200:
            raise SystemExit(f"Invalid condition for {r['label']}: {v.text}")
    profiles = requests.get(f"{tunarr}/stream-selection-profiles").json()
    existing = next((p for p in profiles if p["name"] == PROFILE_NAME), None)
    body = {"name": PROFILE_NAME, "rules": rules}
    if args.dry_run:
        profile_id = existing["uuid"] if existing else "(new)"
    elif existing:
        if existing["rules"] != rules:
            requests.put(f"{tunarr}/stream-selection-profiles/{existing['uuid']}", json=body).raise_for_status()
            logger.info("Updated profile rules (%d rules)", len(rules))
        profile_id = existing["uuid"]
    else:
        profile_id = requests.post(f"{tunarr}/stream-selection-profiles", json=body).json()["uuid"]
        logger.info("Created profile %s", profile_id)

    # 2. Channels carrying any listed film
    keys = {str(m["ratingKey"]) for m, _ in resolved}
    channels = requests.get(f"{tunarr}/channels").json()
    targets = []
    for ch in channels:
        prog = requests.get(f"{tunarr}/channels/{ch['id']}/programming").json()
        ids = {i.get("id") for i in prog.get("lineup", [])}
        if any(str((prog["programs"].get(i, {}).get("program") or prog["programs"].get(i, {})).get("externalId")) in keys
               for i in ids if i in prog["programs"]):
            targets.append(ch)
    logger.info("%d channels carry listed films", len(targets))
    if not args.dry_run:
        for ch in targets:
            if not ch.get("subtitlesEnabled"):
                full = requests.get(f"{tunarr}/channels/{ch['id']}").json()
                full["subtitlesEnabled"] = True
                requests.put(f"{tunarr}/channels/{ch['id']}", json=full).raise_for_status()
        before = json.loads(container_python(SET_PROFILE_SQL, profile_id, json.dumps([c["id"] for c in targets])))
        changed = [u for u, p in before.items() if p != profile_id]
        logger.info("Linked profile to %d channel(s) (%d changed)", len(targets), len(changed))

    # 3. Pre-extract English text subtitles that aren't cached yet
    media_source = next(s["id"] for s in requests.get(f"{tunarr}/media-sources").json() if s["type"] == "plex")
    lookup = requests.post(f"{tunarr}/programming/batch/lookup",
                           json={"externalIds": [f"plex|{media_source}|{k}" for k in keys]}).json()
    uuids_by_key = collections.defaultdict(list)
    for uuid, p in lookup.items():
        uuids_by_key[str(p.get("externalId"))].append(uuid)
    cached = set(subprocess.run(["docker", "exec", "tunarr", "find", CACHE_DIR, "-type", "f"],
                                capture_output=True, text=True).stdout.split())
    todo = collections.defaultdict(list)
    for m, _ in resolved:
        meta = plex.get(f"{plex_url}/library/metadata/{m['ratingKey']}").json()["MediaContainer"]["Metadata"][0]
        part = meta["Media"][0]["Part"][0]
        for s in part.get("Stream", []):
            if (s.get("streamType") == 3 and s.get("languageCode") == "eng" and not s.get("forced")
                    and not s.get("key") and s.get("codec") in TEXT_CODECS):
                for uuid in uuids_by_key.get(str(m["ratingKey"]), []):
                    h = hashlib.md5(f"{uuid}plex{media_source}{m['ratingKey']}{s['index']}{s['codec']}".encode()).hexdigest()
                    path = f"{CACHE_DIR}/{h[:2]}/{h[-2:]}/{h}.{s['codec']}"
                    if path not in cached:
                        todo[part["file"]].append((s["index"], s["codec"], path))
    logger.info("%d file(s) need subtitle extraction", len(todo))
    if args.dry_run:
        return
    for f, tracks in todo.items():
        cmd = ["docker", "exec", "tunarr", "nice", "-n", "19", "ffmpeg", "-nostdin", "-hide_banner",
               "-loglevel", "error", "-y", "-i", f]
        for idx, codec, path in tracks:
            subprocess.run(["docker", "exec", "tunarr", "mkdir", "-p", os.path.dirname(path)])
            cmd += ["-map", f"0:{idx}", "-c:s", "copy", f"{path}.tmp.{codec}"]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
        for idx, codec, path in tracks:
            subprocess.run(["docker", "exec", "tunarr", "sh", "-c",
                            f"test -s '{path}.tmp.{codec}' && mv '{path}.tmp.{codec}' '{path}'"])
        logger.info("Extracted %d track(s) from %s%s", len(tracks), f.rsplit("/", 1)[-1],
                    f" (ffmpeg: {r.stderr.strip()[:200]})" if r.returncode else "")


if __name__ == "__main__":
    main()
