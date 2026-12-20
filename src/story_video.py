"""
story_video.py
--------------
Baut aus Stimmen, Bildern und Musik das fertige Geschichten-Video (Full HD):

  Intro-Karte "Tiny Tune Bear Stories" + Folgentitel
  -> ein Bild pro Szene mit sanftem Zoom/Schwenk und weichen Ueberblendungen
  -> Outro-Karte
  + Stimmen mit Pausen, leiser Musikteppich (bei Intro/Outro lauter)
  + Untertitel in der Farbe der sprechenden Figur
"""

import copy
import math
import shutil
import subprocess
import wave
from pathlib import Path

from .config import resolve
from .subtitles import _ass_color, _escape, _ts
from .video_assembler import (MOVES, CardSegment, SceneSegment,
                              _final_encode, _render_frames)

RATE = 44100


# --------------------------------------------------------------------------
# Zeitleiste
# --------------------------------------------------------------------------

def build_timeline(episode: dict, voices: list[dict], settings: dict) -> dict:
    """Legt fest, wann jeder Satz beginnt und wie lange jede Szene dauert."""
    tm = settings["stories"].get("timing", {})
    g = lambda k, d: float(tm.get(k, d))          # noqa: E731
    t = 0.0
    k = 0
    segments, placements, sub_lines = [], [], []
    for i, scene in enumerate(episode["scenes"]):
        kind = scene["type"]
        start = t
        t += g("intro_lead", 1.6) if kind == "intro" else \
            g("scene_pad_before", 0.35)
        prev = None
        for line in scene["lines"]:
            v = voices[k]
            k += 1
            if prev is not None:
                t += g("gap_same", 0.35) if prev == line["speaker"] else \
                    g("gap_change", 0.55)
            placements.append((Path(v["wav"]), t))
            if kind == "scene":
                sub_lines.append({
                    "speaker": line["speaker"],
                    "words": [{"text": w["text"], "start": t + w["start"],
                               "end": t + w["end"]} for w in v["words"]]})
            t += v["duration"]
            prev = line["speaker"]
        t += {"intro": g("intro_tail", 1.2),
              "outro": g("outro_tail", 3.5)}.get(kind,
                                                g("scene_pad_after", 0.7))
        if kind == "scene":
            t = max(t, start + g("min_scene", 3.5))
        segments.append({"index": i, "kind": kind, "start": start, "end": t})
    intro_end = next((s["end"] for s in segments if s["kind"] == "intro"), 0.0)
    outro_start = next((s["start"] for s in segments
                        if s["kind"] == "outro"), t)
    return {"duration": t, "segments": segments, "placements": placements,
            "sub_lines": sub_lines, "intro_end": intro_end,
            "outro_start": outro_start}


# --------------------------------------------------------------------------
# Ton
# --------------------------------------------------------------------------

def _voice_track(timeline: dict, out: Path) -> Path:
    total = int(math.ceil(timeline["duration"] * RATE))
    buf = bytearray(total * 2)
    for wav_path, start in timeline["placements"]:
        with wave.open(str(wav_path), "rb") as w:
            if w.getframerate() != RATE or w.getnchannels() != 1:
                raise RuntimeError(f"Unerwartetes Audioformat: {wav_path}")
            data = w.readframes(w.getnframes())
        pos = int(round(start * RATE)) * 2
        end = min(len(buf), pos + len(data))
        buf[pos:end] = data[:end - pos]
    with wave.open(str(out), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(bytes(buf))
    return out


def _probe(path: Path) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                        "format=duration", "-of",
                        "default=noprint_wrappers=1:nokey=1", str(path)],
                       capture_output=True, text=True, check=True)
    return float(r.stdout.strip())


def _loop_bed(bed: Path, total: float, out: Path, xfade: float = 4.0) -> Path:
    """Musik mit weichen Uebergaengen so oft aneinanderhaengen, bis sie
    die ganze Folge lang ist."""
    dur = _probe(bed)
    copies = 1 if dur >= total else \
        int(math.ceil((total - dur) / max(1.0, dur - xfade))) + 1
    cmd = ["ffmpeg", "-y", "-loglevel", "error"]
    for _ in range(copies):
        cmd += ["-i", str(bed)]
    if copies == 1:
        filt = f"[0:a]atrim=0:{total:.3f}[m]"
    else:
        chain, last = [], "[0:a]"
        for c in range(1, copies):
            lab = f"[x{c}]"
            chain.append(f"{last}[{c}:a]acrossfade=d={xfade}:c1=tri:c2=tri{lab}")
            last = lab
        chain.append(f"{last}atrim=0:{total:.3f}[m]")
        filt = ";".join(chain)
    subprocess.run(cmd + ["-filter_complex", filt, "-map", "[m]",
                          "-ar", str(RATE), "-ac", "2", str(out)],
                   check=True, capture_output=True)
    return out


def mix_audio(timeline: dict, bed: Path | None, settings: dict,
              work: Path) -> Path:
    voice = _voice_track(timeline, work / "voices.wav")
    out = work / "story_audio.wav"
    total = timeline["duration"]
    norm = "loudnorm=I=-16:TP=-1.5:LRA=11"
    if not bed:
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i",
                        str(voice), "-af", norm, "-ar", str(RATE), "-ac", "2",
                        str(out)], check=True, capture_output=True)
        return out
    m = settings["stories"].get("music", {})
    low, high = float(m.get("volume", 0.09)), float(m.get("card_volume", 0.24))
    ie, os_ = timeline["intro_end"], timeline["outro_start"]
    # bei Intro/Outro lauter, waehrend der Geschichte leise (weiche Rampen)
    vol = (f"{low}+{high - low}*max(clip(({ie:.2f}-t)/1.5,0,1),"
           f"clip((t-{os_:.2f})/1.5,0,1))")
    looped = _loop_bed(bed, total, work / "music_loop.wav")
    filt = (f"[1:a]volume='{vol}':eval=frame,afade=t=in:d=1.0,"
            f"afade=t=out:st={max(0.0, total - 3):.2f}:d=3[m];"
            f"[0:a]aformat=channel_layouts=stereo[v];"
            f"[v][m]amix=inputs=2:duration=first:normalize=0,{norm}[out]")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(voice),
                    "-i", str(looped), "-filter_complex", filt,
                    "-map", "[out]", "-ar", str(RATE), "-ac", "2", str(out)],
                   check=True, capture_output=True)
    return out


# --------------------------------------------------------------------------
# Untertitel
# --------------------------------------------------------------------------

def _chunks(words: list[dict], max_chars: int) -> list[list[dict]]:
    """Saetze in gut lesbare Stuecke (hoechstens zwei Zeilen) teilen."""
    sentences, cur = [], []
    for w in words:
        cur.append(w)
        if w["text"].rstrip('"\'').endswith((".", "!", "?", "...", "—")):
            sentences.append(cur)
            cur = []
    if cur:
        sentences.append(cur)

    def length(ws):
        return sum(len(x["text"]) + 1 for x in ws)

    def split_long(ws):
        if length(ws) <= max_chars or len(ws) < 4:
            return [ws]
        # am Komma nahe der Mitte teilen, sonst in der Mitte
        mid = length(ws) / 2
        best, best_d, run = None, None, 0
        for i, x in enumerate(ws[:-1]):
            run += len(x["text"]) + 1
            d = abs(run - mid) - (12 if x["text"].endswith((",", ";", ":"))
                                  else 0)
            if best_d is None or d < best_d:
                best, best_d = i + 1, d
        return split_long(ws[:best]) + split_long(ws[best:])

    pieces = [p for s in sentences for p in split_long(s)]
    merged = []
    for p in pieces:
        if merged and length(merged[-1]) + length(p) <= max_chars * 0.6:
            merged[-1] = merged[-1] + p          # sehr kurze Saetze zusammen
        else:
            merged.append(p)
    return merged


def build_story_ass(sub_lines: list[dict], settings: dict, out_path: Path,
                    font_name: str = "Poppins") -> Path:
    cfg = settings["stories"]
    w, h = cfg["width"], cfg["height"]
    colors = settings["brand"]["colors"]
    size = round(h * float(cfg.get("subtitle_size", 0.064)))
    # halbtransparenter dunkler Kasten hinter dem Text: gut lesbar auf
    # jedem (hellen) Bild, die Farbe zeigt, wer spricht
    pad = max(6, round(size * 0.2))
    margin_v, margin_lr = round(h * 0.055), round(w * 0.1)
    sub_colors = {k: v for k, v in cfg.get("subtitle_colors", {}).items()
                  if not k.startswith("_")}
    box = _ass_color(colors["dark_brown"], alpha=0x30)
    back = _ass_color("#000000", alpha=0xFF)
    styles = []
    for role in sorted(set(list(sub_colors) + ["narrator"])):
        col = _ass_color(sub_colors.get(role, "#FFFFFF"))
        styles.append(
            f"Style: {role},{font_name},{size},{col},{col},{box},{back},"
            f"-1,0,0,0,100,100,1,0,3,{pad},0,2,"
            f"{margin_lr},{margin_lr},{margin_v},1")
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {w}
PlayResY: {h}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
{chr(10).join(styles)}

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    max_chars = int(cfg.get("subtitle_max_chars", 70))
    items = []
    for line in sub_lines:
        style = line["speaker"] if line["speaker"] in sub_colors else "narrator"
        for ch in _chunks(line["words"], max_chars):
            items.append({"style": style, "start": ch[0]["start"],
                          "end": ch[-1]["end"],
                          "text": " ".join(x["text"] for x in ch)})
    events = []
    for i, it in enumerate(items):
        start = max(0.0, it["start"] - 0.12)
        end = it["end"] + 0.35
        if i + 1 < len(items):
            nxt = items[i + 1]["start"] - 0.12
            # kurze Luecke: Untertitel bis zum naechsten stehen lassen
            end = nxt - 0.04 if nxt - end < 0.5 else min(end, nxt - 0.04)
        if i > 0:
            start = max(start, events[-1][1] + 0.02)
        events.append((start, max(end, start + 0.6), it))
    rows = [f"Dialogue: 0,{_ts(s)},{_ts(e)},{it['style']},,0,0,0,,"
            f"{{\\fad(120,120)}}{_escape(it['text'])}"
            for s, e, it in events]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(header + "\n".join(rows) + "\n", encoding="utf-8")
    return out_path


# --------------------------------------------------------------------------
# Video
# --------------------------------------------------------------------------

def _card_settings(settings: dict) -> dict:
    s = copy.deepcopy(settings)
    s["brand"]["intro_text"] = settings["stories"].get(
        "series_name", "Humbi Bear Stories")
    return s


def render_story(episode: dict, timeline: dict, images: dict[int, Path],
                 audio: Path, ass_path: Path, settings: dict,
                 out_path: Path) -> Path:
    cfg = settings["stories"]
    w, h, fps = cfg["width"], cfg["height"], int(cfg.get("fps", 25))
    work = out_path.parent
    fonts_dir = work / "fonts"
    fonts_dir.mkdir(exist_ok=True)
    font_src = resolve(settings["brand"]["font"])
    if font_src.exists():
        shutil.copy(font_src, fonts_dir / font_src.name)
    if ass_path.parent != work:
        shutil.copy(ass_path, work / "subs.ass")
        ass_name = "subs.ass"
    else:
        ass_name = ass_path.name

    card_cfg = _card_settings(settings)
    title = f"Episode {episode['episode']}: {episode['title']}"
    segs, move = [], 0
    for seg in timeline["segments"]:
        if seg["kind"] in ("intro", "outro"):
            segs.append(CardSegment(card_cfg, seg["kind"], title,
                                    seg["start"], seg["end"], w, h))
            continue
        img = images[seg["index"]]
        s = SceneSegment(img, seg["start"], seg["end"],
                         MOVES[move % len(MOVES)], w, h)
        segs.append(s)
        move += 1
    duration = timeline["duration"]
    segs[-1].end = duration

    intermediate = work / "intermediate.mp4"
    n = int(duration * fps)
    print(f"  Rendere {n} Bilder ({w}x{h}, {fps} fps)...")
    proc = subprocess.Popen(
        ["ffmpeg", "-y", "-loglevel", "error",
         "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}",
         "-r", str(fps), "-i", "-",
         "-i", str(audio.resolve()),
         "-vf", f"ass={ass_name}:fontsdir=fonts",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "16",
         "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
         "-shortest", intermediate.name],
        cwd=work, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        for frame in _render_frames(segs, duration, fps,
                                    float(cfg.get("crossfade_sec", 0.8))):
            proc.stdin.write(frame)
        proc.stdin.close()
    except BrokenPipeError:
        pass
    err = proc.stderr.read().decode(errors="ignore")
    if proc.wait() != 0:
        raise RuntimeError(f"ffmpeg (Rendern) fehlgeschlagen: {err[-800:]}")

    enc = {"crf": cfg.get("crf", 22), "max_file_mb": cfg.get("max_file_mb"),
           "audio_kbps": cfg.get("audio_kbps", 160)}
    _final_encode(intermediate, out_path, duration, enc)
    intermediate.unlink(missing_ok=True)
    size_mb = out_path.stat().st_size / 1024 / 1024
    print(f"  Video fertig: {out_path.name} ({size_mb:.1f} MB, "
          f"{duration / 60:.1f} min)")
    return out_path
