"""
music_generator.py
------------------
Erzeugt das gesungene Lied ueber die ElevenLabs Music API.

Ablauf:
  1. Aus den Abschnitten des Liedes wird ein "composition plan" gebaut
     (Abschnitt, Dauer, Liedzeilen, Stil).
  2. POST /v1/music/detailed mit with_timestamps=true liefert Audio plus
     Wort-Zeitstempel fuer die Karaoke-Untertitel.
  3. Fehlen die Zeitstempel, wird die Forced-Alignment-API genutzt.
     Klappt auch das nicht, verteilt lyrics_timing.py die Woerter
     gleichmaessig auf die Abschnitte.

Setup:
  ELEVENLABS_API_KEY als Umgebungsvariable / GitHub Secret.
"""

import email.parser
import email.policy
import json
import os
import subprocess
import time
from pathlib import Path

import requests

from .songs import SongError, is_card, is_lullaby

API_BASE = "https://api.elevenlabs.io/v1"

DEFAULT_LOCAL_STYLES = {
    "intro": ["short cheerful instrumental intro"],
    "outro": ["gentle instrumental ending, soft fade out"],
    "chorus": ["catchy sing-along chorus, a bit fuller"],
    "verse": ["clear simple melody"],
    "bridge": ["playful change, softer"],
}


def _api_key() -> str:
    key = os.environ.get("ELEVENLABS_API_KEY", "")
    if not key:
        raise RuntimeError("ELEVENLABS_API_KEY ist nicht gesetzt.")
    return key


def build_composition_plan(song: dict, settings: dict) -> dict:
    music = settings["music"]
    sections = []
    for s in song["sections"]:
        kind = next((k for k in DEFAULT_LOCAL_STYLES
                     if k in s["name"].lower()), "verse")
        sections.append({
            "section_name": s["name"],
            "positive_local_styles": list(s.get("styles")
                                          or DEFAULT_LOCAL_STYLES[kind])
            + list(s.get("extra_styles", [])),
            "negative_local_styles": (["vocals"] if is_card(s) else [])
            + list(s.get("negative_styles", [])),
            "duration_ms": int(round(float(s["duration_sec"]) * 1000)),
            "lines": list(s.get("lines", [])),
        })
    # Schlaflieder (category lullaby): statt des froehlichen Grundstils
    # (happy, moderate tempo) ein ruhiger Lullaby-Grundstil.
    if is_lullaby(song):
        positive = list(music.get("lullaby_global_styles")
                        or music["global_styles"])
        negative = (list(music["negative_styles"])
                    + list(music.get("lullaby_negative_styles") or []))
    else:
        positive = list(music["global_styles"])
        negative = list(music["negative_styles"])
    # Klassiker (bekannte gemeinfreie Kinderlieder): ausdruecklich die
    # bekannte traditionelle Melodie statt einer neu erfundenen
    # (settings.json -> music.classic_styles, Feld "melody" im Lied).
    if song.get("melody"):
        positive = ([f"sung to {song['melody']}"]
                    + list(music.get("classic_styles") or [])
                    + [p for p in positive if "catchy" not in p.lower()])
        negative = negative + list(music.get("classic_negative_styles") or [])
    return {
        "positive_global_styles": positive + list(song.get("music_style", [])),
        "negative_global_styles": negative,
        "sections": sections,
    }


def _split_multipart(resp: requests.Response) -> tuple[dict, bytes]:
    """Zerlegt die multipart/mixed-Antwort in JSON-Metadaten und Audio."""
    ctype = resp.headers.get("Content-Type", "")
    if "multipart" not in ctype:
        # Fallback: nur Audio zurueckgegeben
        return {}, resp.content
    raw = b"Content-Type: " + ctype.encode() + b"\r\n\r\n" + resp.content
    msg = email.parser.BytesParser(policy=email.policy.default).parsebytes(raw)
    meta, audio = {}, b""
    for part in msg.iter_parts():
        ptype = part.get_content_type()
        payload = part.get_payload(decode=True) or b""
        if ptype == "application/json":
            meta = json.loads(payload.decode("utf-8"))
        elif ptype.startswith("audio/") or ptype == "application/octet-stream":
            audio = payload
    if not audio:
        raise RuntimeError("Antwort enthielt keine Audiodaten.")
    return meta, audio


# --------------------------------------------------------------------------
# Zeitstempel aus beliebig verschachteltem JSON herausziehen
# --------------------------------------------------------------------------

_TEXT_KEYS = ("word", "text", "token")
_START_KEYS = ("start", "start_s", "start_sec", "start_time", "start_ms",
               "startMs", "start_time_ms")
_END_KEYS = ("end", "end_s", "end_sec", "end_time", "end_ms", "endMs",
             "end_time_ms")


def _as_word(d: dict):
    text = next((d[k] for k in _TEXT_KEYS if isinstance(d.get(k), str)), None)
    skey = next((k for k in _START_KEYS if isinstance(d.get(k), (int, float))),
                None)
    ekey = next((k for k in _END_KEYS if isinstance(d.get(k), (int, float))),
                None)
    if text is None or skey is None:
        return None
    start = float(d[skey])
    end = float(d[ekey]) if ekey else start
    is_ms = "ms" in skey.lower()
    return {"text": text, "start": start, "end": end, "_ms": is_ms}


def extract_words(meta) -> list[dict] | None:
    """Sucht die laengste Liste von Wort-Zeitstempeln im JSON."""
    best: list[dict] = []

    def walk(node):
        nonlocal best
        if isinstance(node, list):
            words = [w for w in (_as_word(x) for x in node
                                 if isinstance(x, dict)) if w]
            if len(words) > len(best) and len(words) >= 0.6 * len(node):
                best = words
            for x in node:
                walk(x)
        elif isinstance(node, dict):
            for v in node.values():
                walk(v)

    walk(meta)
    if not best:
        return None
    # Millisekunden erkennen (Schluessel *_ms oder Werte offensichtlich zu gross)
    as_ms = best[0]["_ms"] or max(w["end"] for w in best) > 1200
    out = []
    for w in best:
        s, e = w["start"], max(w["end"], w["start"])
        if as_ms:
            s, e = s / 1000.0, e / 1000.0
        text = w["text"].strip()
        if text:
            out.append({"text": text, "start": s, "end": e})
    return out or None


def forced_alignment(audio_path: Path, lyrics_text: str) -> list[dict] | None:
    """ElevenLabs Forced Alignment: Liedtext + Audio -> Wort-Zeitstempel."""
    try:
        with open(audio_path, "rb") as f:
            resp = requests.post(
                f"{API_BASE}/forced-alignment",
                headers={"xi-api-key": _api_key()},
                files={"file": (audio_path.name, f, "audio/mpeg")},
                data={"text": lyrics_text},
                timeout=180,
            )
        if resp.status_code != 200:
            print(f"Hinweis: Forced Alignment fehlgeschlagen "
                  f"({resp.status_code}): {resp.text[:200]}")
            return None
        return extract_words(resp.json())
    except requests.RequestException as e:
        print(f"Hinweis: Forced Alignment nicht erreichbar: {e}")
        return None


def audio_duration(path: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        capture_output=True, text=True, check=True)
    return float(out.stdout.strip())


RETRY_WAITS = [30, 60, 120, 180, 240]     # Sekunden, zusammen ca. 10 Minuten


def _post_with_retry(body: dict, music: dict) -> requests.Response:
    """ElevenLabs ist manchmal ueberlastet (429 "system_busy") oder hat
    Serverfehler. Dann warten und erneut versuchen, statt den Lauf
    abzubrechen. Andere Antworten (Key, Guthaben, Liedtext) kommen sofort
    zurueck."""
    last = ""
    for attempt in range(len(RETRY_WAITS) + 1):
        try:
            resp = requests.post(
                f"{API_BASE}/music/detailed",
                params={"output_format": music["output_format"]},
                headers={"xi-api-key": _api_key(),
                         "Content-Type": "application/json"},
                json=body,
                timeout=600,
            )
        except requests.ConnectionError as e:
            last = f"keine Verbindung: {e}"
        else:
            busy = resp.status_code == 429 and "quota" not in resp.text.lower()
            if not (busy or resp.status_code >= 500):
                return resp
            last = f"{resp.status_code}: {resp.text[:300]}"
        if attempt < len(RETRY_WAITS):
            wait = RETRY_WAITS[attempt]
            print(f"  ElevenLabs gerade nicht verfuegbar ({last[:120]}), "
                  f"neuer Versuch in {wait} s...")
            time.sleep(wait)
    raise RuntimeError("ElevenLabs nach mehreren Versuchen nicht verfuegbar "
                       f"({last})")



def _rejected(resp: requests.Response) -> bool:
    text_l = resp.text.lower()
    return resp.status_code in (400, 422) and any(
        k in text_l for k in ("bad_prompt", "bad_composition_plan",
                              "copyright", "terms of service"))


def _remember_suggestion(resp: requests.Response, song: dict) -> None:
    """Stilvorschlag des Musikdienstes (composition_plan_suggestion) fuer
    den naechsten Versuch merken (nur globale Stile, nie Liedzeilen)."""
    try:
        sug = (resp.json().get("detail") or {}).get("data", {}).get(
            "composition_plan_suggestion") or {}
    except (ValueError, AttributeError):
        sug = {}
    pos = [str(x) for x in sug.get("positive_global_styles") or [] if x]
    if pos:
        song["_suggested_styles"] = {
            "positive": pos,
            "negative": [str(x) for x in
                         sug.get("negative_global_styles") or [] if x]}
        print("  Vorschlag des Musikdienstes: " + "; ".join(pos)[:300])


def _plan_variants(plan: dict, song: dict, settings: dict):
    """Klassiker: lehnt der Musikdienst den Auftrag ab (z. B.
    "copyrighted_material_detected", obwohl Text und Melodie gemeinfrei
    sind), weitere Versuche mit gleichen Liedzeilen und vorsichtigerer
    Beschreibung: 1. unveraendert (die Pruefung schwankt), 2. Stilvorschlag
    des Dienstes, 3. ohne Liednamen in der Stilbeschreibung."""
    yield plan
    if not song.get("melody"):
        return
    yield plan
    sug = song.pop("_suggested_styles", None)
    own = list(song.get("music_style", []))
    if sug:
        yield {**plan,
               "positive_global_styles": sug["positive"] + own,
               "negative_global_styles": (sug["negative"]
                                          or plan["negative_global_styles"])}
    music = settings["music"]
    neutral = ["sung to a simple, very old traditional public-domain "
               "nursery rhyme melody in its usual well-known form",
               "children's nursery rhyme",
               "clear warm friendly female vocal, every word easy to "
               "understand"]
    neutral += [x for x in music["global_styles"]
                if "catchy" not in x.lower() and x not in neutral]
    yield {**plan,
           "positive_global_styles": neutral + own,
           "negative_global_styles": list(music["negative_styles"])}

def generate_song_audio(song: dict, settings: dict, out_dir: Path) -> dict:
    """
    Gibt {"audio_path", "duration", "words"} zurueck.
    words ist eine Liste {"text","start","end"} in Sekunden oder None.
    Wirft SongError, wenn ElevenLabs das Lied ablehnt (z. B. Liedtext).
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    audio_path = out_dir / "song.mp3"
    meta_path = out_dir / "music_meta.json"
    music = settings["music"]

    # Bereits erzeugt (z. B. bei Wiederholung nach Upload-Fehler)? Wiederverwenden.
    if audio_path.exists() and meta_path.exists():
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    else:
        plan = build_composition_plan(song, settings)
        resp = None
        for attempt, p in enumerate(_plan_variants(plan, song, settings)):
            if attempt:
                print(f"  Musikdienst hat abgelehnt, Versuch {attempt + 1} "
                      "mit vorsichtigerer Stilbeschreibung (Text bleibt)...")
            body = {
                "composition_plan": p,
                "model_id": music["model_id"],
                "with_timestamps": True,
            }
            resp = _post_with_retry(body, music)
            if not _rejected(resp) or not song.get("melody"):
                break
            # Ablehnungen kosten nichts; die Liedzeilen bleiben gleich,
            # nur die Stilbeschreibung wird vorsichtiger (siehe
            # _plan_variants). Vorschlag des Dienstes merken.
            _remember_suggestion(resp, song)
        text_l = resp.text.lower()
        if _rejected(resp):
            # Inhalt abgelehnt (z. B. Liedtext) -> dieses Lied ueberspringen
            raise SongError(f"ElevenLabs hat das Lied abgelehnt "
                            f"({resp.status_code}): {resp.text[:400]}")
        if resp.status_code != 200:
            # Alles andere (Key, Guthaben, Format) ist kein Liedproblem
            raise RuntimeError(f"ElevenLabs Fehler ({resp.status_code}): "
                               f"{resp.text[:400]}")
        meta, audio = _split_multipart(resp)
        audio_path.write_bytes(audio)
        meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")

    duration = audio_duration(audio_path)
    words = extract_words(meta)
    if not words:
        lyrics_text = "\n".join(line for s in song["sections"]
                                for line in s.get("lines", []))
        words = forced_alignment(audio_path, lyrics_text)

    print(f"  Audio: {duration:.1f} s, Wort-Zeitstempel: "
          f"{len(words) if words else 'keine'}")
    return {"audio_path": audio_path, "duration": duration, "words": words}
