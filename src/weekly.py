"""
weekly.py
---------
Wochenplan der langen Videos (seit Dezember 2026, Ziel: Wiedergabezeit statt
Masse):

  compilation  Sammelvideo, 30-45 Minuten, Samstag 07:00 UTC
               (src/compilation.py)
  lullaby      Schlaflied-Video, 60-90 Minuten, Sonntag 17:00 UTC
               (src/lullaby.py)

Ersatz am Sonntag (Owner-Regel 5.12.2026, lullaby.fallback_compilation):
Faellt das Schlaflied-Video aus (zu wenige ruhige Lieder pro Bildstil), kommt
stattdessen ein zweites Sammelvideo (30-45 Minuten) mit einem anderen Thema
als das Samstags-Sammelvideo derselben Woche. Es wird als "compilation" mit
"replaces": "lullaby" eingetragen (gilt fuer den Doppelt-Schutz wie jedes
Sammelvideo) und zaehlt fuer die Woche als erledigter Sonntag. Sobald das
Schlaflied-Video wieder moeglich ist, laeuft Sonntag automatisch wieder als
Schlaflied-Video.

Dieses Modul entscheidet nur, OB ein langes Video faellig ist, und prueft,
dass keine Zusammenstellung doppelt hochgeladen wird. Es braucht nur die
Standardbibliothek, weil scripts/check_due.py es ohne Zusatzpakete laedt.

Regeln (config/settings.json -> compilation / lullaby):
  weekday   0 = Montag ... 6 = Sonntag (UTC)
  hour_utc  ab dieser Stunde faellig; ein verpasster Termin wird nur am
            selben Tag nachgeholt (nicht am naechsten Tag)
  Pro Kalenderwoche hoechstens ein Video je Art. Hoechstens
  max_attempts_per_day Versuche am Tag (spart Laufzeit, wenn z. B. zu wenige
  Lieder da sind).

Protokoll in config/published.json:
  compilations     jedes hochgeladene lange Video mit "kind", "songs"
                   (Reihenfolge wie im Video) und "status" (uploaded oder
                   uncertain = an Make uebergeben, Antwort fehlt; zaehlt als
                   hochgeladen, damit nichts doppelt hochgeht)
  weekly_attempts  Versuche mit Ergebnis (gekuerzt auf die letzten 60)

Doppelt-Schutz (Owner-Regel: nichts doppelt hochladen):
  - Dieselbe Liederliste (gleiche Lieder in gleicher Reihenfolge) wird nie ein
    zweites Mal hochgeladen, egal welche Art.
  - Sammelvideos: auch nicht dieselben Lieder in anderer Reihenfolge, und
    hoechstens max_overlap (Anteil) Lieder aus einem frueheren Sammelvideo.
  - Schlaflied-Videos: Lieder duerfen wiederkommen (es gibt nur wenige ruhige
    Lieder), die Liste muss aber neu sein; mit require_new_song = true
    zusaetzlich mindestens ein Lied, das im letzten Schlaflied-Video fehlte.
"""

from datetime import datetime, timedelta, timezone

KINDS = ("compilation", "lullaby")
DEFAULTS = {
    "compilation": {"weekday": 5, "hour_utc": 7},
    "lullaby": {"weekday": 6, "hour_utc": 17},
}
MAX_ATTEMPT_LOG = 60


def _parse(ts: str) -> datetime:
    d = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def cfg(settings: dict, kind: str) -> dict:
    base = dict(DEFAULTS.get(kind, {}))
    base.update(settings.get(kind) or {})
    return base


def kind_of(entry: dict) -> str:
    """Alte Eintraege (vor Dezember 2026) haben kein "kind": Sammelvideo."""
    return entry.get("kind") or "compilation"


def history(state: dict, kind: str | None = None) -> list[dict]:
    """Alle hochgeladenen (oder unsicher uebergebenen) langen Videos."""
    return [c for c in state.get("compilations", [])
            if kind is None or kind_of(c) == kind]


def _same_week(a: datetime, b: datetime) -> bool:
    return a.isocalendar()[:2] == b.isocalendar()[:2]


def done_this_week(state: dict, kind: str, now: datetime) -> bool:
    """Diese Woche schon erledigt? Ein Ersatz-Sammelvideo (replaces) zaehlt
    fuer die Art, die es ersetzt (Sonntag: Schlaflied-Video)."""
    for c in state.get("compilations", []):
        if kind_of(c) != kind and c.get("replaces") != kind:
            continue
        if c.get("special"):
            continue
        if c.get("date") and _same_week(_parse(c["date"]), now):
            return True
    return False


def attempts_today(state: dict, kind: str, now: datetime) -> int:
    return sum(1 for a in state.get("weekly_attempts", [])
               if a.get("kind") == kind and a.get("date")
               and _parse(a["date"]).date() == now.date())


def last_attempt(state: dict) -> datetime | None:
    ts = [_parse(a["date"]) for a in state.get("weekly_attempts", [])
          if a.get("date")]
    return max(ts) if ts else None


def due_kinds(settings: dict, state: dict,
              now: datetime | None = None) -> list[tuple[str, str]]:
    """Faellige lange Videos als [(kind, Grund)], Sammelvideo zuerst."""
    now = now or datetime.now(timezone.utc)
    out = []
    for kind in KINDS:
        c = cfg(settings, kind)
        if not c.get("enabled"):
            continue
        if now.weekday() != int(c["weekday"]) or now.hour < int(c["hour_utc"]):
            continue
        if done_this_week(state, kind, now):
            continue
        if attempts_today(state, kind, now) >= int(
                c.get("max_attempts_per_day", 2)):
            continue
        name = "Sammelvideo" if kind == "compilation" else "Schlaflied-Video"
        out.append((kind, f"{name} ist faellig ({c['hour_utc']}:00 UTC)."))
    return out


def themes_this_week(state: dict, now: datetime) -> set[str]:
    """Themen der Sammelvideos derselben Kalenderwoche (z. B. Samstag), damit
    das Sonntags-Ersatz-Sammelvideo ein anderes Thema bekommt."""
    return {c["theme"] for c in history(state, "compilation")
            if c.get("theme") and c.get("date")
            and _same_week(_parse(c["date"]), now)}


def log_attempt(state: dict, kind: str, result: str, note: str = "") -> None:
    log = state.setdefault("weekly_attempts", [])
    log.append({"kind": kind, "date": now_iso(), "result": result,
                "note": note[:300]})
    del log[:-MAX_ATTEMPT_LOG]


# --------------------------------------------------------------------------
# Doppelt-Schutz
# --------------------------------------------------------------------------

def duplicate_problem(kind: str, songs: list[str], state: dict,
                      settings: dict) -> str | None:
    """Grund, warum diese Liederliste nicht hochgeladen werden darf, sonst
    None."""
    if not songs:
        return "keine Lieder"
    seq = list(songs)
    for c in history(state):
        if list(c.get("songs") or []) == seq:
            return (f"genau diese Liste lief schon am {c.get('date', '?')[:10]}"
                    f" ({c.get('title', '')[:60]})")
    c = cfg(settings, kind)
    if kind == "compilation":
        new = set(seq)
        limit = float(c.get("max_overlap", 0.3))
        for old in history(state, "compilation"):
            prev = set(old.get("songs") or [])
            if not prev:
                continue
            if prev == new:
                return (f"dieselben Lieder wie am {old.get('date', '?')[:10]} "
                        "(nur andere Reihenfolge)")
            share = len(new & prev) / len(new)
            if share > limit:
                return (f"{share:.0%} der Lieder waren schon im Sammelvideo vom "
                        f"{old.get('date', '?')[:10]} (erlaubt {limit:.0%})")
    if kind == "lullaby" and c.get("require_new_song"):
        prev = history(state, "lullaby")
        if prev and set(seq) <= set(prev[-1].get("songs") or []):
            return "kein neues ruhiges Lied seit dem letzten Schlaflied-Video"
    return None


def record(state: dict, kind: str, entry: dict) -> dict:
    """Langes Video eintragen (zaehlt auch beim YouTube-Tageslimit)."""
    full = {"date": now_iso(), "kind": kind, **entry}
    state.setdefault("compilations", []).append(full)
    return full


def usage(state: dict) -> dict[str, int]:
    """Wie oft jedes Lied schon in langen Videos war."""
    n: dict[str, int] = {}
    for c in history(state):
        for sid in set(c.get("songs") or []):
            n[sid] = n.get(sid, 0) + 1
    return n


def week_seed(now: datetime | None = None) -> int:
    now = now or datetime.now(timezone.utc)
    y, w, _ = now.isocalendar()
    return y * 100 + w


def recent_attempt(state: dict, now: datetime,
                   minutes: int = 50) -> bool:
    t = last_attempt(state)
    return bool(t and now - t < timedelta(minutes=minutes))


# --------------------------------------------------------------------------
# Bildstil (Owner-Regel 3.12.2026): alte Lieder (OpenAI-Bilder) und neue
# Lieder (Gemini-Bilder) nie im selben langen Video mischen
# --------------------------------------------------------------------------

STYLES = ("gemini", "openai")          # Reihenfolge = Vorrang
DEFAULT_GEMINI_SINCE = "2026-12-03"    # erstes Gemini-Lied: vryro6IXqDw


def image_style(song: dict, state: dict, settings: dict) -> str:
    """'gemini' oder 'openai'. Feld image_style im Lied gewinnt, sonst
    entscheidet das Veroeffentlichungsdatum (images.gemini_since, UTC-Tag):
    ab diesem Tag neu, davor alt. Noch nicht veroeffentlicht = neu."""
    if song.get("image_style") in STYLES:
        return song["image_style"]
    since = str((settings.get("images") or {}).get(
        "gemini_since", DEFAULT_GEMINI_SINCE))
    dates = [e.get("date", "") for e in state.get("published", [])
             if e.get("id") == song.get("id")]
    if not dates:
        return "gemini"
    return "gemini" if min(dates)[:10] >= since else "openai"


def by_style(songs: list, state: dict, settings: dict,
             key=lambda x: x) -> dict[str, list]:
    """Lieder nach Bildstil getrennt (Reihenfolge bleibt erhalten).
    key holt das Lied aus einem Eintrag (z. B. aus (Wertung, Lied))."""
    out: dict[str, list] = {s: [] for s in STYLES}
    for item in songs:
        out[image_style(key(item), state, settings)].append(item)
    return out
