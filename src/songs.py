"""
songs.py
--------
Liederkatalog (songs/*.json), Pruefung, Mindestlaenge und Auswahl der
naechsten noch nicht veroeffentlichten Lieder.

Format eines Liedes (songs/<id>.json):
{
  "id": "twinkle-twinkle-little-star",
  "title": "Twinkle Twinkle Little Star",
  "source": "traditional: ..."  oder  "original",
  "language": "en",
  "learning_goal": "...",
  "tags": ["..."],
  "music_style": ["gentle lullaby", "music box"],
  "sections": [
    {"name": "Intro",   "duration_sec": 6},
    {"name": "Verse 1", "duration_sec": 15, "lines": ["..."], "scene": "..."},
    {"name": "Chorus",  "duration_sec": 15, "lines": ["..."], "scene": "..."},
    {"name": "Outro",   "duration_sec": 8}
  ]
}
Intro und Outro sind instrumental; dort zeigt das Video die Baeren-Karten.
"""

import copy
import hashlib
import json
import re
from datetime import datetime, timezone

from .config import SONGS_DIR, STATE_PATH

CARD_SECTIONS = ("intro", "outro")


class SongError(Exception):
    """Lied ist fehlerhaft oder wurde vom Musikdienst abgelehnt."""


def slugify(text: str) -> str:
    text = re.sub(r"[^a-z0-9]+", "-", text.lower().replace("'", "")).strip("-")
    return text[:60] or "song"


def is_card(section: dict) -> bool:
    return section["name"].strip().lower() in CARD_SECTIONS


def sung_sections(song: dict) -> list[dict]:
    return [s for s in song["sections"] if s.get("lines")]


def total_duration(song: dict) -> float:
    return sum(float(s["duration_sec"]) for s in song["sections"])


# --------------------------------------------------------------------------
# Laden und Pruefen
# --------------------------------------------------------------------------

def validate(song: dict) -> list[str]:
    problems = []
    for key in ("id", "title", "sections"):
        if not song.get(key):
            problems.append(f"Feld '{key}' fehlt")
    if problems:
        return problems
    if not sung_sections(song):
        problems.append("keine gesungenen Abschnitte")
    for i, s in enumerate(song["sections"]):
        if "name" not in s or "duration_sec" not in s:
            problems.append(f"Abschnitt {i}: 'name' oder 'duration_sec' fehlt")
            continue
        if not 3 <= float(s["duration_sec"]) <= 120:
            problems.append(f"Abschnitt '{s['name']}': Dauer 3-120 s")
        if s.get("lines") and not s.get("scene"):
            problems.append(f"Abschnitt '{s['name']}': 'scene' fehlt")
        for line in s.get("lines", []):
            if len(line) > 200:
                problems.append(f"Zeile zu lang: {line[:40]}...")
    return problems


def load_catalog() -> list[dict]:
    songs = []
    for path in sorted(SONGS_DIR.glob("*.json")):
        song = json.loads(path.read_text(encoding="utf-8"))
        problems = validate(song)
        if problems:
            print(f"WARNUNG: {path.name} uebersprungen: {'; '.join(problems)}")
            continue
        songs.append(song)
    return songs


# --------------------------------------------------------------------------
# Kurzes Intro
# --------------------------------------------------------------------------

def shorten_intro(song: dict, max_sec: float) -> dict:
    """Kopie mit hoechstens max_sec Sekunden instrumentalem Intro.
    Die YouTube-Statistik zeigte, dass Zuschauer nach gut 15 Sekunden
    abspringen; der Gesang soll deshalb fast sofort beginnen. 3 Sekunden
    ist die kuerzeste Abschnittslaenge, die der Musikdienst annimmt."""
    song = copy.deepcopy(song)
    for s in song["sections"]:
        if s["name"].strip().lower() == "intro":
            s["duration_sec"] = min(float(s["duration_sec"]), float(max_sec))
    return song


# --------------------------------------------------------------------------
# Mindestlaenge
# --------------------------------------------------------------------------

def ensure_min_duration(song: dict, min_sec: float) -> dict:
    """
    Gibt eine Kopie zurueck, die mindestens min_sec (+3 s Puffer) lang ist.
    Fehlt Laenge, werden vor dem Outro abwechselnd die erste Strophe und
    der Refrain wiederholt (wie bei klassischen Kinderliedern), sonst nur
    der Refrain bzw. der letzte gesungene Abschnitt.
    """
    song = copy.deepcopy(song)
    target = min_sec + 3
    sections = song["sections"]

    chorus = next((s for s in sections
                   if s.get("lines") and "chorus" in s["name"].lower()), None)
    verse = next((s for s in sections
                  if s.get("lines") and "verse" in s["name"].lower()), None)
    templates = [verse, chorus] if (verse and chorus) else \
        [chorus or sung_sections(song)[-1]]

    guard = 0
    while total_duration(song) < target and guard < 10:
        template = templates[guard % len(templates)]
        repeat = copy.deepcopy(template)
        repeat["name"] = f"{template['name']} (Repeat)"
        outro_idx = next((i for i, s in enumerate(sections)
                          if s["name"].strip().lower() == "outro"),
                         len(sections))
        sections.insert(outro_idx, repeat)
        guard += 1
    return song


# --------------------------------------------------------------------------
# Veroeffentlichungs-Status
# --------------------------------------------------------------------------

def load_state() -> dict:
    if STATE_PATH.exists():
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    return {"published": [], "failed": []}


def save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, indent=2, ensure_ascii=False),
                          encoding="utf-8")


def mark_published(state: dict, song: dict, video_id: str | None) -> None:
    state["published"].append({
        "id": song["id"],
        "title": song["title"],
        "video_id": video_id,
        "date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    })


def mark_attempt(state: dict, song: dict) -> None:
    """Merkt sich jeden Produktionsversuch (fuer die Tagesgrenze)."""
    state.setdefault("attempts", []).append({
        "id": song["id"],
        "date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    })
    # nur die letzten 200 Versuche behalten
    state["attempts"] = state["attempts"][-200:]


def mark_failed(state: dict, song: dict, reason: str) -> None:
    state["failed"].append({
        "id": song["id"],
        "title": song["title"],
        "reason": reason[:300],
        "date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    })


def _order_key(song: dict) -> str:
    # Feste, aber gemischte Reihenfolge: Klassiker und eigene Lieder
    # wechseln sich ab, statt alphabetisch zu laufen.
    return hashlib.sha1(song["id"].encode()).hexdigest()


def _focus_score(song: dict, focus: dict) -> int:
    """-1 = Thema läuft laut Statistik gut (früher dran), +1 = schwach
    (später dran), 0 = neutral. Wörter aus settings.json songwriter.focus."""
    text = " ".join([song.get("title", ""), song.get("learning_goal", ""),
                     " ".join(song.get("tags", []))]).lower()

    def hits(words) -> int:
        return sum(1 for w in words or []
                   if re.search(r"\b" + re.escape(str(w).lower()), text))

    diff = hits(focus.get("lower")) - hits(focus.get("boost"))
    return (diff > 0) - (diff < 0)


def _prepared_ids(images_cfg: dict) -> set[str]:
    """Lieder mit vorproduzierten Szenenbildern (assets/prepared/<id>/)."""
    from .config import resolve
    base = resolve(images_cfg.get("prepared_dir", "assets/prepared"))
    if not base.is_dir():
        return set()
    return {d.name for d in base.iterdir()
            if d.is_dir() and any(d.glob("scene_*"))}


def is_lullaby(song: dict) -> bool:
    """Schlaflied fuer das Sonntags-Schlaflied-Video ("category": "lullaby")."""
    return str(song.get("category") or "").lower() == "lullaby"


def interleave_lullabies(queue: list[dict], every: int,
                         since_last: int = 10**6) -> list[dict]:
    """Schlaflieder (category lullaby) zwischen die normalen Lieder streuen:
    nach jedem Schlaflied kommen every-1 normale Lieder (every=2:
    Schlaflied, Lied, Schlaflied, Lied ...). since_last = wie viele normale
    Lieder seit dem letzten veroeffentlichten Schlaflied erschienen sind
    (die Warteschlange wird jeden Tag neu berechnet, so bleibt der
    Wechsel ueber die Tage erhalten). Sind die Schlaflieder aufgebraucht,
    folgen die normalen Lieder; die Reihenfolge innerhalb beider Gruppen
    bleibt erhalten. every <= 0 = nicht einflechten."""
    if every <= 0:
        return queue
    calm = [s for s in queue if is_lullaby(s)]
    rest = [s for s in queue if not is_lullaby(s)]
    out: list[dict] = []
    gap = since_last
    while calm or rest:
        if calm and (gap >= every - 1 or not rest):
            out.append(calm.pop(0))
            gap = 0
        else:
            out.append(rest.pop(0))
            gap += 1
    return out


def songs_since_lullaby(catalog: list[dict], state: dict) -> int:
    """Anzahl veroeffentlichter Lieder seit dem letzten Schlaflied."""
    calm = {s["id"] for s in catalog if is_lullaby(s)}
    # Klassiker zaehlen nicht mit: sie haben ihren eigenen Platz
    # (interleave_classics), sonst kaeme in jeden anderen Platz ein
    # Schlaflied und die vorproduzierten Lieder kaemen nie dran.
    classic = {s["id"] for s in catalog if is_classic(s)}
    n = 0
    for e in reversed(state.get("published", [])):
        if e["id"] in calm:
            return n
        if e["id"] not in classic:
            n += 1
    return 10**6


CLASSIC_REJECT_LIMIT = 3


def pending_songs(catalog: list[dict], state: dict,
                  focus: dict | None = None,
                  images_cfg: dict | None = None,
                  schedule: dict | None = None) -> list[dict]:
    # Klassiker, die der Musikdienst nur abgelehnt hat (Pruefung schwankt),
    # bekommen an bis zu CLASSIC_REJECT_LIMIT Liedtagen einen neuen Versuch
    classic_ids = {s["id"] for s in catalog if is_classic(s)}
    rejected: dict[str, int] = {}
    for e in state["failed"]:
        if (e["id"] in classic_ids
                and "abgelehnt" in str(e.get("reason", ""))):
            rejected[e["id"]] = rejected.get(e["id"], 0) + 1
    done = ({e["id"] for e in state["published"]}
            | {e["id"] for e in state["failed"]
               if not (e["id"] in rejected
                       and rejected[e["id"]] < CLASSIC_REJECT_LIMIT)}
            | {e["id"] for e in state.get("pending_uploads", [])})
    if focus is None or images_cfg is None or schedule is None:
        try:
            from .config import load_settings
            settings = load_settings()
        except Exception:  # noqa: BLE001
            settings = {}
        if focus is None:
            focus = settings.get("songwriter", {}).get("focus") or {}
        if images_cfg is None:
            images_cfg = settings.get("images") or {}
        if schedule is None:
            schedule = settings.get("schedule") or {}
    # Lieder mit fertigen Bildern (assets/prepared) kommen zuerst dran und
    # warten nicht auf not_before (settings.json -> images.prepared_first).
    prepared = (_prepared_ids(images_cfg)
                if images_cfg.get("prepared_first", True) else set())
    # not_before (optional, "JJJJ-MM-TT", UTC): Lied wartet bis zu diesem Tag
    today = datetime.now(timezone.utc).date().isoformat()
    queue = sorted([s for s in catalog if s["id"] not in done
                    and (s["id"] in prepared
                         or str(s.get("not_before") or "") <= today)],
                   key=lambda s: (s["id"] not in prepared,
                                  _focus_score(s, focus), _order_key(s)))
    # Schlaflieder (fuer das Sonntags-Schlaflied-Video) wechseln sich mit
    # den normalen Liedern ab, statt wegen der Statistik-Wertung ganz hinten
    # zu landen. Vor schedule.lullaby_from erst nach den vorproduzierten
    # Liedern, ab lullaby_from auch zwischen ihnen (die vorproduzierten
    # bleiben vor allen anderen normalen Liedern).
    # Bekannte Klassiker (gemeinfreie Kinderlieder, "classic": true) laufen
    # getrennt: jedes classic_every-te Lied ist ein Klassiker (siehe unten).
    classics = [s for s in queue if is_classic(s)]
    queue = [s for s in queue if not is_classic(s)]
    every = int(schedule.get("lullaby_every", 2))
    since = songs_since_lullaby(catalog, state)
    if today >= str(schedule.get("lullaby_from") or "9999"):
        queue = interleave_lullabies(queue, every, since)
    else:
        head = [s for s in queue if s["id"] in prepared]
        tail = [s for s in queue if s["id"] not in prepared]
        queue = head + interleave_lullabies(tail, every, since)
    return interleave_classics(queue, classics, schedule, catalog, state,
                               today)


# --------------------------------------------------------------------------
# Klassiker (bekannte gemeinfreie Kinderlieder)
# --------------------------------------------------------------------------

def is_classic(song: dict) -> bool:
    """Bekanntes, gemeinfreies Kinderlied ("classic": true im Lied)."""
    return bool(song.get("classic"))


def songs_since_classic(catalog: list[dict], state: dict) -> int:
    """Anzahl veroeffentlichter Lieder seit dem letzten Klassiker."""
    ids = {s["id"] for s in catalog if is_classic(s)}
    n = 0
    for e in reversed(state.get("published", [])):
        if e["id"] in ids:
            return n
        n += 1
    return 10**6


def _classic_key(song: dict) -> tuple:
    # Lieder mit Termin (publish_by, z. B. Weihnachtslieder) zuerst, dann
    # die feste Reihenfolge classic_order, dann die ID.
    return (str(song.get("publish_by") or "9999-12-31"),
            int(song.get("classic_order", 999)), song["id"])


def interleave_classics(queue: list[dict], classics: list[dict],
                        schedule: dict, catalog: list[dict], state: dict,
                        today: str) -> list[dict]:
    """Klassiker zwischen die anderen Lieder streuen (settings.json ->
    schedule.classic_every): nach jedem Klassiker kommen classic_every-1
    andere Lieder (3 = jedes 3. Lied, bei 1 Lied pro Tag 2-3 pro Woche).
    Vor schedule.classic_from gar keine Klassiker; classic_every <= 0 =
    Klassiker erst, wenn sonst nichts mehr da ist. Ein Klassiker mit
    publish_by (JJJJ-MM-TT) kommt spaetestens classic_deadline_days Tage
    vorher sofort dran, damit z. B. Weihnachtslieder vor Weihnachten
    erscheinen."""
    if not classics:
        return queue
    classics = sorted(classics, key=_classic_key)
    every = int(schedule.get("classic_every", 3))
    if today < str(schedule.get("classic_from") or "0000") or every <= 0:
        return queue + classics
    from datetime import date, timedelta
    lead = int(schedule.get("classic_deadline_days", 3))
    soon = (date.fromisoformat(today) + timedelta(days=lead)).isoformat()
    urgent = [s for s in classics if str(s.get("publish_by") or "9999") <= soon]
    classics = [s for s in classics if s not in urgent]
    out: list[dict] = list(urgent)
    rest = list(queue)
    pattern = str(schedule.get("classic_pattern") or "").upper()
    if pattern and set(pattern) <= {"C", "O"} and "C" in pattern:
        # Fester Wechsel, z. B. "CCO" = Klassiker, Klassiker, anderes Lied.
        # Die Stelle im Muster ergibt sich aus der Zahl der seit
        # classic_from veroeffentlichten Lieder (die Warteschlange wird
        # jeden Lauf neu berechnet).
        since = str(schedule.get("classic_from") or "0000")
        n = sum(1 for e in state.get("published", [])
                if str(e.get("date", ""))[:10] >= since) + len(out)
        while classics or rest:
            want = pattern[n % len(pattern)] == "C"
            if classics and (want or not rest):
                out.append(classics.pop(0))
            else:
                out.append(rest.pop(0))
            n += 1
        return out
    gap = 0 if urgent else songs_since_classic(catalog, state)
    while classics or rest:
        if classics and (gap >= every - 1 or not rest):
            out.append(classics.pop(0))
            gap = 0
        else:
            out.append(rest.pop(0))
            gap += 1
    return out


def mark_short(state: dict, song: dict, short_id: str | None) -> None:
    """Traegt die ID des YouTube Shorts beim Lied ein."""
    for entry in reversed(state["published"]):
        if entry["id"] == song["id"]:
            entry["short_video_id"] = short_id
            # fuer das YouTube-Tageslimit (src/upload_budget.py)
            entry["short_date"] = datetime.now(timezone.utc).isoformat(
                timespec="seconds")
            return
