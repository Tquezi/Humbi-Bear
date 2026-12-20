"""
upload_budget.py
----------------
YouTube laesst pro Kanal nur eine begrenzte Zahl Uploads in 24 Stunden zu
(bei neuen Kanaelen etwa 6, egal ob Video, Short oder Geschichte). Darueber
lehnt YouTube jeden weiteren Upload ab ("The user has exceeded the number
of videos they may upload"). Make zeigt das leider nur als
"[403] Forbidden" an.

Dieses Modul zaehlt die eigenen Uploads der letzten 24 Stunden
(config/published.json: Lieder und Shorts, stories/_status.json:
Geschichten) und rechnet aus, wann wieder ein Platz frei ist. So laedt die
Pipeline nur hoch, wenn YouTube es auch annimmt, und erzeugt keine neuen
Lieder, solange fertige Videos noch warten.

Einstellung (config/settings.json -> youtube):
  daily_upload_limit  Uploads pro 24 Stunden (Standard 4). Darf der Kanal
                      mehr (z. B. nach dem Freischalten der erweiterten
                      Funktionen bei YouTube), hier hochsetzen.

Lehnt YouTube trotzdem wegen des Limits ab (das genaue Limit veroeffentlicht
YouTube nicht, abgelehnte Versuche scheinen mitzuzaehlen), versucht die
Pipeline 24 Stunden lang gar nichts (upload_blocked_until in
config/published.json). Bei anderen Fehlern wird nach 50 Minuten erneut
versucht.

Nur Standardbibliothek: wird auch von scripts/check_due.py benutzt.
"""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATE_PATH = ROOT / "config" / "published.json"
STORIES_PATH = ROOT / "stories" / "_status.json"
SETTINGS_PATH = ROOT / "config" / "settings.json"

WINDOW = timedelta(hours=24)
MARGIN = timedelta(minutes=5)
DEFAULT_LIMIT = 4


def _parse(ts: str) -> datetime:
    d = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _load(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _now(now: datetime | None) -> datetime:
    return now or datetime.now(timezone.utc)


def fmt(t: datetime) -> str:
    """Uhrzeit fuer Meldungen, z. B. '21:05 UTC'."""
    return t.astimezone(timezone.utc).strftime("%H:%M UTC")


def limit(settings: dict | None = None) -> int:
    settings = settings if settings is not None else _load(SETTINGS_PATH)
    try:
        return max(1, int(settings.get("youtube", {})
                          .get("daily_upload_limit", DEFAULT_LIMIT)))
    except (TypeError, ValueError):
        return DEFAULT_LIMIT


def upload_times(state: dict | None = None,
                 stories: dict | None = None) -> list[datetime]:
    """Zeitpunkte aller eigenen Uploads (Lieder, Shorts, Geschichten)."""
    state = state if state is not None else _load(STATE_PATH)
    stories = stories if stories is not None else _load(STORIES_PATH)
    times = []
    for e in state.get("published", []):
        if not e.get("date"):
            continue
        times.append(_parse(e["date"]))
        if e.get("short_video_id"):
            times.append(_parse(e.get("short_date") or e["date"]))
    for ep in (stories.get("episodes") or {}).values():
        if ep.get("uploaded") and ep.get("uploaded_at"):
            times.append(_parse(ep["uploaded_at"]))
    for c in state.get("compilations", []):      # Sammelvideos
        if c.get("date"):
            times.append(_parse(c["date"]))
    return sorted(times)


def recent(now: datetime | None = None, state: dict | None = None,
           stories: dict | None = None) -> list[datetime]:
    now = _now(now)
    return [t for t in upload_times(state, stories) if now - t < WINDOW]


def free_at(needed: int = 1, now: datetime | None = None,
            settings: dict | None = None, state: dict | None = None,
            stories: dict | None = None) -> datetime:
    """Ab wann sind mindestens `needed` Upload-Plaetze frei?
    (now, wenn schon jetzt genug frei sind)"""
    now = _now(now)
    state = state if state is not None else _load(STATE_PATH)
    lim = limit(settings)
    needed = max(1, min(needed, lim))
    rec = recent(now, state, stories)
    must_expire = len(rec) - (lim - needed)
    t = now if must_expire <= 0 else rec[must_expire - 1] + WINDOW + MARGIN
    blocked = state.get("upload_blocked_until")
    if blocked:
        t = max(t, _parse(blocked))
    return t


def has_room(needed: int = 1, now: datetime | None = None,
             settings: dict | None = None, state: dict | None = None,
             stories: dict | None = None) -> bool:
    now = _now(now)
    return free_at(needed, now, settings, state, stories) <= now


def block(state: dict, err=None, now: datetime | None = None) -> datetime:
    """Upload abgelehnt: Pause bis zum naechsten Versuch.
    Tageslimit (err.limit oder Fehler unbekannt): 24 Stunden ab jetzt.
    Anderer Fehler (z. B. Make kurz gestoert): 50 Minuten."""
    now = _now(now)
    if err is not None and not getattr(err, "limit", True):
        until = now + timedelta(minutes=50)
    else:
        until = now + WINDOW + MARGIN
    old = state.get("upload_blocked_until")
    if old and _parse(old) > until:
        until = _parse(old)
    state["upload_blocked_until"] = until.isoformat(timespec="seconds")
    return until


def unblock(state: dict, now: datetime | None = None) -> None:
    """Nach einem erfolgreichen Upload die Sperre entfernen."""
    if state.get("upload_blocked_until") and \
            _parse(state["upload_blocked_until"]) <= _now(now):
        state.pop("upload_blocked_until", None)
