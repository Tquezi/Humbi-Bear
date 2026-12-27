"""
check_due.py
------------
Entscheidet, ob jetzt ein Video faellig ist. Laeuft stuendlich in GitHub
Actions und braucht nur Python ohne Zusatzpakete.

Regeln (Einstellungen in config/settings.json -> "schedule"):
  - Pro Tag gibt es feste Zeitfenster (UTC), z. B. 6, 12 und 18 Uhr.
  - Ein Video ist faellig, wenn das naechste offene Zeitfenster erreicht ist.
    Startet GitHub einen Lauf verspaetet oder gar nicht, holt der naechste
    stuendliche Lauf das Video nach.
  - Sind mehrere Zeitfenster verpasst (GitHub startet geplante Laeufe oft
    Stunden zu spaet), werden bis zu max_catch_up Videos in einem Lauf
    nachgeholt.
  - Sicherheitsgrenze: nach max_failed_attempts_per_day fehlgeschlagenen
    Versuchen an einem Tag wird nichts mehr versucht (spart Kosten).
  - YouTube-Tageslimit (src/upload_budget.py): fertige, vorgemerkte Videos
    gehen zuerst raus; ein neues Lied gibt es nur, wenn YouTube Platz hat.
  - Seit 28.12.2026: neue Lieder nur an den Liedtagen schedule.weekdays
    (3-4 pro Woche), Zeitfenster slot_hours_utc (13 UTC = 8 Uhr US-Ostkueste
    im Winter). Vorher: 1 neues Lied pro Tag. Zusaetzlich ist der
    Lauf faellig, wenn ein langes Video dran ist (src/weekly.py: Samstag
    07:00 Sammelvideo, Sonntag 17:00 Schlaflied-Video). count ist dann die
    Zahl der NEUEN Lieder (0 = nur das lange Video).

Ausgabe: schreibt "due=true" oder "due=false" und die Aufgabe ("task=video")
nach $GITHUB_OUTPUT. Spaeter kann hier auch "task=story" stehen.
"""

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def _budget():
    """src/upload_budget.py (nur Standardbibliothek) laden."""
    try:
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from src import upload_budget
        return upload_budget
    except Exception as e:  # noqa: BLE001
        print(f"Hinweis: upload_budget nicht ladbar ({e}).")
        return None


def weekly_due(now: datetime, settings: dict, state: dict) -> str:
    """Grund, wenn ein langes Video faellig ist (src/weekly.py), sonst ''."""
    try:
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from src import weekly
    except Exception as e:  # noqa: BLE001
        print(f"Hinweis: weekly nicht ladbar ({e}).")
        return ""
    if weekly.recent_attempt(state, now):
        return ""
    return " ".join(r for _, r in weekly.due_kinds(settings, state, now))


def is_due(now: datetime | None = None) -> tuple[bool, str, int]:
    """Wie _slot_due, aber mit dem YouTube-Tageslimit (src/upload_budget.py):
      - Vorgemerkte Uploads (fertige Videos) gehen zuerst raus, sobald
        YouTube wieder Platz hat, auch ausserhalb der Zeitfenster.
      - Ein neues Lied wird nur erzeugt, wenn nichts mehr wartet und Video
        und Short Platz haben. Sonst wartet das Zeitfenster einfach, der
        stuendliche Lauf prueft erneut."""
    now = now or datetime.now(timezone.utc)
    due, reason, count = _slot_due(now)
    if not due:
        count = 0
    state_path = ROOT / "config" / "published.json"
    state = (json.loads(state_path.read_text(encoding="utf-8"))
             if state_path.exists() else {})
    settings = json.loads((ROOT / "config" / "settings.json")
                          .read_text(encoding="utf-8"))
    # Lange Videos (Samstag Sammelvideo, Sonntag Schlaflied-Video)
    long_due = weekly_due(now, settings, state)
    if long_due:
        reason = f"{reason} {long_due}"
    budget = _budget()
    if budget is None:
        return due or bool(long_due), reason, count
    if long_due and not due:
        if not budget.has_room(1, now, settings, state):
            at = budget.free_at(1, now, settings, state)
            return False, (f"{reason} Aber das YouTube-Tageslimit ist "
                           f"erreicht, ab {budget.fmt(at)}."), 0
        return True, reason, 0
    pend = state.get("pending_uploads") or []
    if pend:
        if not budget.has_room(1, now, settings, state):
            at = budget.free_at(1, now, settings, state)
            return False, (f"{reason} {len(pend)} fertige(s) Video(s) warten "
                           "auf einen freien YouTube-Platz (Tageslimit), "
                           f"ab {budget.fmt(at)}."), 0
        ready = [p for p in pend if not p.get("last_try")
                 or now - _parse(p["last_try"]) >= timedelta(minutes=50)]
        if ready:
            return True, (f"{reason} Vorgemerkter Upload ({len(ready)}) wird "
                          "hochgeladen."), (count if due else 0)
        return False, f"{reason} Vorgemerkter Upload wurde gerade versucht.", 0
    if due:
        needed = 2 if settings.get("shorts", {}).get("youtube") else 1
        if not budget.has_room(needed, now, settings, state):
            at = budget.free_at(needed, now, settings, state)
            return False, (f"{reason} Aber das YouTube-Tageslimit ist "
                           f"erreicht, neues Lied ab {budget.fmt(at)}."), 0
    return due, reason, count


def _slot_due(now: datetime) -> tuple[bool, str, int]:
    settings = json.loads((ROOT / "config" / "settings.json")
                          .read_text(encoding="utf-8"))
    sched = settings.get("schedule", {})
    slots = sorted(sched.get("slot_hours_utc", [6, 12, 18]))
    max_fail = sched.get("max_failed_attempts_per_day", 3)
    max_catch_up = sched.get("max_catch_up", 2)

    state_path = ROOT / "config" / "published.json"
    state = (json.loads(state_path.read_text(encoding="utf-8"))
             if state_path.exists() else {})
    today = now.date()
    published = [_parse(e["date"]) for e in state.get("published", [])]
    attempts = [_parse(e["date"]) for e in state.get("attempts", [])]

    pub_today = sum(1 for d in published if d.date() == today)
    att_today = sum(1 for d in attempts if d.date() == today)
    failed_today = max(0, att_today - pub_today)

    # Seit 28.12.2026: neue Lieder nur an festen Wochentagen (3-4 pro Woche
    # statt taeglich), schedule.weekdays: 0 = Montag ... 6 = Sonntag (UTC).
    # Leer = jeden Tag.
    days = sched.get("weekdays")
    if days and today.weekday() not in [int(d) for d in days]:
        names = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]
        return False, ("Heute kein Liedtag (Liedtage: "
                       + ", ".join(names[int(d) % 7] for d in days) + ")."), 0
    if pub_today >= len(slots):
        return False, f"Heute schon {pub_today} Videos veroeffentlicht.", 0
    if failed_today >= max_fail:
        return False, (f"Heute schon {failed_today} fehlgeschlagene Versuche, "
                       "warte bis morgen."), 0
    next_slot = slots[pub_today]
    if now.hour < next_slot:
        return False, (f"Naechstes Video ab {next_slot}:00 UTC "
                       f"({pub_today} von {len(slots)} heute)."), 0
    recent = [d for d in attempts + published if now - d < timedelta(minutes=50)]
    if recent:
        return False, "Vor weniger als 50 Minuten lief schon ein Versuch.", 0
    reached = sum(1 for h in slots if now.hour >= h)
    count = max(1, min(reached - pub_today, max_catch_up))
    return True, (f"Video {pub_today + 1} von {len(slots)} heute ist faellig "
                  f"(Zeitfenster {next_slot}:00 UTC), {count} in diesem Lauf."), count


if __name__ == "__main__":
    due, reason, count = is_due()
    print(reason)
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write(f"due={'true' if due else 'false'}\n")
            f.write("task=video\n")
            f.write(f"count={count}\n")
