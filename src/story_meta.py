"""
story_meta.py
-------------
YouTube-Texte fuer die Geschichten (Englisch) und der Stand der Folgen
(stories/_status.json).

Regeln fuer "Made for Kids" wie bei den Liedern: keine Aufforderung an
Kinder zu kommentieren, keine Links fuer Kinder; die Einladung zum
Abonnieren richtet sich an Eltern.
"""

import json
from datetime import datetime, timezone

from .config import resolve

STORIES_DIR = resolve("stories")
STATUS_PATH = STORIES_DIR / "_status.json"

BASE_TAGS = ["kids stories", "stories for kids", "story time",
             "bedtime stories", "toddler stories", "preschool stories",
             "english stories for kids", "friendship stories",
             "humbi bear", "humbi bear stories", "tiny tune bear", "little bear",
             "finn the fox", "honey hollow"]


def _clean(text: str) -> str:
    return text.replace("<", "").replace(">", "")


def build_story_metadata(ep: dict, settings: dict) -> dict:
    cfg = settings["stories"]
    series = cfg.get("series_name", "Humbi Bear Stories")
    channel = settings["brand"]["channel_name"]
    n = ep["episode"]
    title = f"{ep['title']} | {series} Ep. {n} | Story for Kids"
    if len(title) > 100:
        title = f"{ep['title']} | {series} Ep. {n}"
    title = _clean(title)[:100]

    per_chapter = cfg.get("episodes_per_chapter", 10)
    in_chapter = (n - 1) % per_chapter + 1
    parts = [ep["summary"]]
    if ep.get("lesson"):
        parts.append(f"Today's little lesson: {ep['lesson']}")
    parts.append(
        f"{series} · Chapter {ep['chapter']}: {ep['chapter_title']} · "
        f"Episode {in_chapter} of {per_chapter}")
    parts.append(
        "Gentle stories from Honey Hollow for toddlers and preschoolers, "
        "told with friendly voices, colourful pictures and English "
        "subtitles. Little Bear loves music and lives with Mama Bear and "
        "Papa Bear in a round little hut at the edge of the meadow. Story "
        "by story, he learns about friendship, feelings and helping each "
        "other.")
    if ep.get("cast"):
        parts.append("In this episode: " + ", ".join(ep["cast"]))
    parts.append(f"Parents: subscribe to {channel} for sing-along songs "
                 "every day and a new story every week.")
    parts.append("Pictures, voices and music were created with the help of "
                 "AI tools and put together by the Humbi Bear team.")
    parts.append("#kidsstories #storytime #humbibear")
    description = _clean("\n\n".join(parts))[:4900]

    tags, total = [], 0
    for t in list(ep.get("tags", [])) + [ep["title"].lower()] + BASE_TAGS:
        t = _clean(t).strip()
        if not t or t in tags:
            continue
        if total + len(t) + 2 > 480:
            break
        tags.append(t)
        total += len(t) + 2

    up = settings["upload"]
    meta = {
        "title": title,
        "description": description,
        "tags": tags,
        "category_id": up["category_id"],
        "made_for_kids": up["made_for_kids"],
        "contains_synthetic_media": up["contains_synthetic_media"],
        "privacy_status": cfg.get("privacy_status", "private"),
        "default_language": "en",
    }
    if cfg.get("playlist_id"):
        meta["playlist_id"] = cfg["playlist_id"]
    return meta


# --------------------------------------------------------------------------
# Folgen und Stand
# --------------------------------------------------------------------------

def load_episodes() -> list[dict]:
    eps = []
    for p in sorted(STORIES_DIR.glob("ep*.json")):
        ep = json.loads(p.read_text(encoding="utf-8"))
        ep.setdefault("id", p.stem)
        eps.append(ep)
    return eps


def load_status() -> dict:
    if STATUS_PATH.exists():
        data = json.loads(STATUS_PATH.read_text(encoding="utf-8"))
    else:
        data = {}
    data.setdefault("_hinweis", (
        "Stand der Geschichten. Eine Folge mit 'uploaded': true wird nicht "
        "nochmal erzeugt. Zum Wiederholen den Eintrag der Folge loeschen."))
    data.setdefault("episodes", {})
    return data


def save_status(status: dict) -> None:
    STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATUS_PATH.write_text(json.dumps(status, ensure_ascii=False, indent=2)
                           + "\n", encoding="utf-8")


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def hours_since(iso: str) -> float:
    t = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return (datetime.now(timezone.utc) - t).total_seconds() / 3600


def next_episode(episodes: list[dict], status: dict) -> dict | None:
    """Erste Folge, die noch nicht hochgeladen ist. Folgen werden nie
    uebersprungen, damit die Reihenfolge der Geschichte stimmt."""
    for ep in episodes:
        if not status["episodes"].get(ep["id"], {}).get("uploaded"):
            return ep
    return None


def find_episode(episodes: list[dict], wanted: str) -> dict | None:
    """'ep002', '2' oder '002' -> Folge."""
    w = wanted.strip().lower()
    if w.isdigit():
        w = f"ep{int(w):03d}"
    return next((e for e in episodes if e["id"] == w), None)
