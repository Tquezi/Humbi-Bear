"""
story_voice.py
--------------
Spricht alle Saetze einer Folge mit ElevenLabs (Text zu Sprache).
Der Endpunkt "with-timestamps" liefert zu jedem Buchstaben die Zeit im
Audio. Daraus entstehen die Wort-Zeiten fuer die Untertitel.

Jede Rolle hat ihre Stimme aus dem Casting (settings.json -> stories ->
voices) und eigene Stimm-Einstellungen (voice_settings).

Ergebnis je Satz: WAV-Datei (44,1 kHz, mono) + Woerter mit Zeiten.
Fertige Saetze werden im Arbeitsordner zwischengespeichert, ein erneuter
Lauf kostet dann keine Zeichen.
"""

import base64
import hashlib
import json
import os
import subprocess
import threading
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

API = "https://api.elevenlabs.io/v1"
RATE = 44100


class VoiceError(RuntimeError):
    pass


_added: set[str] = set()
_add_lock = threading.Lock()


def _add_library_voice(role: str, voice_id: str, cfg: dict) -> bool:
    """Bibliotheksstimme in 'Meine Stimmen' speichern (einmalig noetig, wenn
    ElevenLabs die Stimme sonst nicht findet)."""
    owner = cfg.get("voice_owners", {}).get(role)
    if not owner:
        return False
    with _add_lock:
        if voice_id in _added:
            return True
        resp = requests.post(f"{API}/voices/add/{owner}/{voice_id}",
                             headers={"xi-api-key": _api_key(),
                                      "Content-Type": "application/json"},
                             json={"new_name": f"TTB {role}"[:40]},
                             timeout=60)
        print(f"  Stimme fuer {role} in 'Meine Stimmen' gespeichert "
              f"({resp.status_code}).")
        _added.add(voice_id)
        time.sleep(2)
        return resp.status_code == 200


def _api_key() -> str:
    key = os.environ.get("ELEVENLABS_API_KEY", "")
    if not key:
        raise VoiceError("ELEVENLABS_API_KEY ist nicht gesetzt.")
    return key


def voice_settings(role: str, cfg: dict) -> dict:
    vs = cfg.get("voice_settings", {})
    out = dict(vs.get("default", {}))
    out.update(vs.get(role, {}))
    return out


def words_from_alignment(alignment: dict) -> list[dict]:
    """Buchstaben-Zeiten -> Woerter {"text","start","end"}."""
    chars = alignment.get("characters") or []
    starts = alignment.get("character_start_times_seconds") or []
    ends = alignment.get("character_end_times_seconds") or []
    words, cur, ws, we = [], "", 0.0, 0.0
    for ch, s, e in zip(chars, starts, ends):
        if ch.isspace():
            if cur:
                words.append({"text": cur, "start": ws, "end": we})
                cur = ""
            continue
        if not cur:
            ws = float(s)
        cur += ch
        we = float(e)
    if cur:
        words.append({"text": cur, "start": ws, "end": we})
    return words


def even_words(text: str, duration: float, lead: float = 0.1) -> list[dict]:
    """Notloesung ohne Zeitstempel: Woerter gleichmaessig verteilen."""
    parts = text.split()
    if not parts:
        return []
    span = max(0.2, duration - lead - 0.1) / len(parts)
    return [{"text": w, "start": lead + i * span, "end": lead + (i + 1) * span}
            for i, w in enumerate(parts)]


def _to_wav(src: Path, dst: Path, keep_until: float | None = None) -> float:
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src),
           "-ac", "1", "-ar", str(RATE), "-sample_fmt", "s16"]
    if keep_until:
        cmd += ["-t", f"{keep_until:.3f}"]
    subprocess.run(cmd + [str(dst)], check=True, capture_output=True)
    with wave.open(str(dst), "rb") as w:
        return w.getnframes() / w.getframerate()


def _request(text: str, voice_id: str, role: str, cfg: dict,
             prev_text: str | None, next_text: str | None) -> dict:
    vs = voice_settings(role, cfg)
    body = {"text": text, "model_id": cfg.get("tts_model",
                                              "eleven_multilingual_v2"),
            "voice_settings": vs}
    if prev_text:
        body["previous_text"] = prev_text
    if next_text:
        body["next_text"] = next_text
    params = {"output_format": cfg.get("tts_output_format", "mp3_44100_128")}
    headers = {"xi-api-key": _api_key(), "Content-Type": "application/json"}
    last = ""
    tried_add = False
    for attempt in range(6):
        try:
            resp = requests.post(f"{API}/text-to-speech/{voice_id}/with-timestamps",
                                 params=params, headers=headers, json=body,
                                 timeout=180)
        except requests.RequestException as e:
            last = str(e)
            time.sleep(5 * (attempt + 1))
            continue
        if resp.status_code == 200:
            return resp.json()
        last = f"{resp.status_code}: {resp.text[:300]}"
        if resp.status_code in (401, 403):
            raise VoiceError(
                "ElevenLabs verweigert Text zu Sprache "
                f"({last}). Beim API-Key muss 'Text zu Sprache' erlaubt sein.")
        if resp.status_code in (400, 422) and "speed" in body["voice_settings"] \
                and "speed" in resp.text.lower():
            # aeltere Modelle kennen "speed" nicht -> ohne nochmal
            body["voice_settings"] = {k: v for k, v in vs.items()
                                      if k != "speed"}
            continue
        if resp.status_code in (400, 404) and "voice" in resp.text.lower() \
                and not tried_add:
            tried_add = True
            _add_library_voice(role, voice_id, cfg)
            continue
        if resp.status_code in (400, 404, 422):
            raise VoiceError(f"ElevenLabs lehnt den Satz ab ({last}).")
        # 429 (zu viele gleichzeitig) oder Serverfehler -> warten
        time.sleep(6 * (attempt + 1))
    raise VoiceError(f"Text zu Sprache fehlgeschlagen ({last}).")


def _speak_one(job: dict, cfg: dict, out_dir: Path) -> dict:
    key = hashlib.sha1(json.dumps(
        [job["text"], job["voice_id"], voice_settings(job["role"], cfg),
         cfg.get("tts_model"), job.get("prev"), job.get("next")],
        sort_keys=True).encode()).hexdigest()[:12]
    base = out_dir / f"line_{job['index']:03d}_{key}"
    wav, meta_path = base.with_suffix(".wav"), base.with_suffix(".json")
    if wav.exists() and meta_path.exists():
        return json.loads(meta_path.read_text(encoding="utf-8"))

    data = _request(job["text"], job["voice_id"], job["role"], cfg,
                    job.get("prev"), job.get("next"))
    mp3 = base.with_suffix(".mp3")
    mp3.write_bytes(base64.b64decode(data["audio_base64"]))
    align = data.get("alignment") or data.get("normalized_alignment") or {}
    words = words_from_alignment(align)
    # Stille am Ende kuerzen (Pausen setzt die Zeitleiste selbst)
    keep = words[-1]["end"] + 0.3 if words else None
    duration = _to_wav(mp3, wav, keep)
    if not words:
        words = even_words(job["text"], duration)
    mp3.unlink(missing_ok=True)
    meta = {"index": job["index"], "role": job["role"], "text": job["text"],
            "wav": str(wav), "duration": duration, "words": words}
    meta_path.write_text(json.dumps(meta, indent=1), encoding="utf-8")
    return meta


def _demo_one(job: dict, out_dir: Path) -> dict:
    """Ersatzstimme fuer Tests ohne API: leiser Ton je Rolle."""
    n = len(job["text"].split())
    duration = 0.35 + n * 0.36
    freq = {"narrator": 330, "little_bear": 440, "finn": 523,
            "mama_bear": 392, "papa_bear": 262, "grandpa_owl": 220}.get(
        job["role"], 300)
    wav = out_dir / f"demo_{job['index']:03d}.wav"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi",
                    "-i", f"sine=frequency={freq}:duration={duration:.2f}",
                    "-af", "volume=0.15", "-ac", "1", "-ar", str(RATE),
                    "-sample_fmt", "s16", str(wav)],
                   check=True, capture_output=True)
    return {"index": job["index"], "role": job["role"], "text": job["text"],
            "wav": str(wav), "duration": duration,
            "words": even_words(job["text"], duration)}


def speak_episode(episode: dict, settings: dict, out_dir: Path,
                  demo: bool = False) -> list[dict]:
    """Gibt fuer jeden Satz der Folge (in Reihenfolge) ein Ergebnis zurueck:
    {"index","role","text","wav","duration","words"}."""
    cfg = settings["stories"]
    voices = cfg["voices"]
    out_dir.mkdir(parents=True, exist_ok=True)

    jobs = []
    for scene in episode["scenes"]:
        lines = scene["lines"]
        for k, line in enumerate(lines):
            role = line["speaker"]
            if role not in voices:
                raise VoiceError(f"Keine Stimme fuer Rolle '{role}' in "
                                 "settings.json -> stories -> voices.")
            prev = lines[k - 1] if k > 0 else None
            nxt = lines[k + 1] if k + 1 < len(lines) else None
            jobs.append({
                "index": len(jobs), "role": role, "voice_id": voices[role],
                "text": line["text"].strip(),
                # Zusammenhang nur innerhalb derselben Stimme mitgeben
                "prev": prev["text"] if prev and prev["speaker"] == role else None,
                "next": nxt["text"] if nxt and nxt["speaker"] == role else None,
            })

    if demo:
        return [_demo_one(j, out_dir) for j in jobs]

    workers = max(1, int(cfg.get("tts_workers", 3)))
    print(f"  {len(jobs)} Saetze, {sum(len(j['text']) for j in jobs)} Zeichen...")
    pool = ThreadPoolExecutor(max_workers=workers)
    try:
        futures = [pool.submit(_speak_one, j, cfg, out_dir) for j in jobs]
        results = [f.result() for f in futures]
    except BaseException:
        # bei einem Fehler keine weiteren Saetze mehr sprechen (kostet Zeichen)
        pool.shutdown(wait=True, cancel_futures=True)
        raise
    pool.shutdown()
    return results
