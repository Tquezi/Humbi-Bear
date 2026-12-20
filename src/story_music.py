"""
story_music.py
--------------
Leiser Musikteppich fuer die Geschichten.

Je Stimmung (gentle, playful, evening ...) wird EINMAL ein Instrumental-
stueck mit der ElevenLabs Music API erzeugt und in stories/music/<stimmung>.mp3
gespeichert (der Workflow speichert den Ordner im Repo). Alle weiteren
Folgen mit dieser Stimmung nutzen dieselbe Datei.

Klappt die Musik nicht, laeuft die Geschichte einfach ohne Musik weiter.
"""

import os
import subprocess
from pathlib import Path

import requests

from .config import resolve

API = "https://api.elevenlabs.io/v1"


def _generate(prompt: str, length_sec: int, out: Path) -> None:
    key = os.environ.get("ELEVENLABS_API_KEY", "")
    if not key:
        raise RuntimeError("ELEVENLABS_API_KEY ist nicht gesetzt.")
    body = {"prompt": prompt, "music_length_ms": int(length_sec * 1000),
            "model_id": "music_v1", "force_instrumental": True}
    for attempt in range(2):
        resp = requests.post(f"{API}/music",
                             params={"output_format": "mp3_44100_128"},
                             headers={"xi-api-key": key,
                                      "Content-Type": "application/json"},
                             json=body, timeout=600)
        if resp.status_code == 200 and resp.content:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(resp.content)
            return
        if resp.status_code == 422 and "force_instrumental" in body:
            body.pop("force_instrumental")       # aeltere API-Version
            continue
        raise RuntimeError(f"ElevenLabs Musik ({resp.status_code}): "
                           f"{resp.text[:300]}")


def _demo_bed(out: Path, length_sec: int) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error",
         "-f", "lavfi", "-i", f"sine=frequency=262:duration={length_sec}",
         "-f", "lavfi", "-i", f"sine=frequency=330:duration={length_sec}",
         "-f", "lavfi", "-i", f"sine=frequency=392:duration={length_sec}",
         "-filter_complex", "amix=inputs=3,volume=0.6,"
         "tremolo=f=0.5:d=0.4", "-ar", "44100", "-ac", "2", str(out)],
        check=True, capture_output=True)


def music_bed(mood: str, settings: dict, demo: bool = False) -> Path | None:
    """Pfad zur Musik fuer diese Stimmung (oder None ohne Musik)."""
    cfg = settings["stories"].get("music", {})
    if not cfg.get("enabled", True):
        return None
    moods = cfg.get("moods", {})
    if mood not in moods:
        mood = next(iter(moods), None)
        if not mood:
            return None
    length = int(cfg.get("length_sec", 150))
    if demo:
        out = resolve(f"assets/output/demo_music/{mood}.mp3")
        if not out.exists():
            _demo_bed(out, length)
        return out
    out = resolve(f"stories/music/{mood}.mp3")
    if out.exists():
        return out
    print(f"  Erzeuge Musikteppich '{mood}' ({length} s, einmalig)...")
    try:
        _generate(moods[mood], length, out)
    except (RuntimeError, requests.RequestException) as e:
        print(f"  Hinweis: keine Musik ({e}). Geschichte ohne Musik.")
        return None
    return out
