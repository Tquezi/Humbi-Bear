"""
song_writer.py
--------------
Schreibt automatisch neue eigene Lieder, wenn der Vorrat zur Neige geht.
Nutzt die OpenAI Chat API (gleicher Key wie fuer die Bilder) mit festem
JSON-Format und den Regeln aus dem Tiny-Tunes-Markenleitfaden.
Neue Lieder landen in songs/ und werden vom Workflow mit committet.
"""

import json
import os
from datetime import date

import requests

from .config import SONGS_DIR
from .songs import slugify, validate

SECTION_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "name": {"type": "string"},
        "lines": {"type": "array", "items": {"type": "string"}},
        "scene": {"type": "string"},
    },
    "required": ["name", "lines", "scene"],
}

SONG_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "songs": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "title": {"type": "string"},
                    "learning_goal": {"type": "string"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                    "music_style": {"type": "array",
                                    "items": {"type": "string"}},
                    "sections": {"type": "array", "items": SECTION_SCHEMA},
                },
                "required": ["title", "learning_goal", "tags",
                             "music_style", "sections"],
            },
        }
    },
    "required": ["songs"],
}

SYSTEM_PROMPT = """You write original songs for "Humbi Bear", a YouTube channel for toddlers and preschoolers (ages 1-5). Every song features the channel mascot: a friendly round light-brown cartoon bear who always wears grey headphones. In lyrics call him "Humbi" (never give him another name).

Rules for every song:
- English, short lines (4-8 words), simple words, lots of repetition, clear end rhymes (AABB or ABCB), strong regular rhythm.
- One gentle learning hook: counting, colours, shapes, animals, feelings, daily routines (brushing teeth, bath, bedtime, tidying up), weather, seasons, kindness, sharing.
- Never: violence, danger, anything scary or sad, food that is unsafe for toddlers, brand names, real people, lyrics or melodies of existing songs.
- Structure exactly: Verse 1, Chorus, Verse 2, Chorus, Verse 3, Chorus, Verse 4, Chorus. Verses and chorus have exactly 4 lines each. The chorus lines are identical every time.
- Each section has a "scene": one or two sentences describing a single illustration for that part. The bear appears in most scenes, doing what the lyrics say. Vary places and actions so the chorus scenes are not all the same. No text or letters in scenes.
- music_style: 3-4 short tags (genre/instruments/mood), e.g. "bouncy ukulele pop", "marimba", "playful".
- tags: 6-10 search terms parents would type, lowercase.
- Titles must be new and different from the existing titles given."""


def write_songs(settings: dict, existing_titles: list[str], count: int) -> list[str]:
    key = os.environ.get("IMAGE_API_KEY", "")
    if not key:
        print("  Liederschreiber: IMAGE_API_KEY fehlt, ueberspringe.")
        return []
    cfg = settings["songwriter"]
    user = (f"Write {count} new songs. Existing titles (do not repeat or "
            f"closely copy): {', '.join(existing_titles[-150:])}")
    # Hinweise aus der Kanalstatistik (settings.json songwriter.focus.prompt)
    hint = (cfg.get("focus") or {}).get("prompt")
    if hint:
        user += "\n\n" + hint
    resp = requests.post(
        "https://api.openai.com/v1/chat/completions",
        headers={"Authorization": f"Bearer {key}"},
        json={
            "model": cfg["model"],
            "messages": [{"role": "system", "content": SYSTEM_PROMPT},
                         {"role": "user", "content": user}],
            "response_format": {"type": "json_schema", "json_schema": {
                "name": "songs", "strict": True, "schema": SONG_SCHEMA}},
            "temperature": 0.9,
        },
        timeout=300,
    )
    if resp.status_code != 200:
        print(f"  Liederschreiber fehlgeschlagen ({resp.status_code}): "
              f"{resp.text[:300]}")
        return []

    data = json.loads(resp.json()["choices"][0]["message"]["content"])
    created = []
    taken = {t.lower() for t in existing_titles}
    for raw in data.get("songs", []):
        if raw["title"].lower() in taken:
            continue
        song = to_song(raw)
        problems = validate(song)
        if problems:
            print(f"  Verworfen ({raw['title']}): {'; '.join(problems)}")
            continue
        path = SONGS_DIR / f"{song['id']}.json"
        if path.exists():
            continue
        path.write_text(json.dumps(song, indent=2, ensure_ascii=False),
                        encoding="utf-8")
        taken.add(raw["title"].lower())
        created.append(song["id"])
        print(f"  Neues Lied: {song['title']}")
    return created


def to_song(raw: dict) -> dict:
    sections = [{"name": "Intro", "duration_sec": 6}]
    for s in raw["sections"]:
        lines = [l.strip() for l in s["lines"] if l.strip()]
        sections.append({
            "name": s["name"],
            "duration_sec": max(10, min(20, round(len(lines) * 3.7))),
            "lines": lines,
            "scene": s["scene"],
        })
    sections.append({"name": "Outro", "duration_sec": 8})
    return {
        "id": slugify(raw["title"]),
        "title": raw["title"].strip(),
        "source": "original",
        "language": "en",
        "learning_goal": raw["learning_goal"],
        "tags": raw["tags"],
        "music_style": raw["music_style"],
        "sections": sections,
        "created": date.today().isoformat(),
        "written_by": "auto",
    }
