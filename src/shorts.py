"""
shorts.py
---------
Baut aus einem fertigen Video einen Hochformat-Clip (9:16) fuer
YouTube Shorts und TikTok.

Aufbau des Clips (1080x1920):
  oben:   Baeren-Avatar, Kanalname, Titel
  Mitte:  die Szenenbilder mit sanftem Zoom, dahinter eine weichgezeichnete,
          vergroesserte Kopie als Hintergrund
  darunter: grosse Karaoke-Untertitel und der Hinweis aufs ganze Lied
Das untere Viertel und der rechte Rand bleiben frei, weil YouTube und
TikTok dort Titel, Beschreibung und Like-Knoepfe einblenden.
Bei Liedern wird Strophe 1 + Refrain genommen (ca. 30-45 Sekunden), bei
Geschichten spaeter der spannendste Moment.
"""

import math
import shutil
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

from .brand_assets import avatar, font, hex_rgb
from .config import resolve
from .subtitles import build_ass
from .video_assembler import MOVES, SceneSegment, _cover


# --------------------------------------------------------------------------
# Ausschnitt waehlen
# --------------------------------------------------------------------------

def pick_song_window(windows: list[dict], min_sec: float,
                     max_sec: float) -> tuple[float, float, list[int]]:
    """Strophe 1 + Refrain (bei Bedarf weitere Abschnitte) als Ausschnitt."""
    sung = [i for i, w in enumerate(windows) if w["section"].get("lines")]
    if not sung:
        raise ValueError("Keine gesungenen Abschnitte.")
    first_chorus = next((i for i in sung
                         if "chorus" in windows[i]["section"]["name"].lower()),
                        sung[0])
    # mit dem Abschnitt vor dem ersten Refrain beginnen (meist Strophe 1)
    before = [i for i in sung if i < first_chorus]
    start_idx = before[-1] if before else first_chorus
    t0 = windows[start_idx]["start"]
    picked = []
    t1 = t0
    for i in range(start_idx, len(windows)):
        w = windows[i]
        if not w["section"].get("lines"):
            break
        if picked and (w["end"] - t0) > max_sec:
            break
        picked.append(i)
        t1 = w["end"]
        if t1 - t0 >= min_sec and i >= first_chorus:
            break
    return max(0.0, t0 - 0.3), min(t1 + 0.6, windows[-1]["end"]), picked


# --------------------------------------------------------------------------
# Rendern
# --------------------------------------------------------------------------

def _rounded(img: Image.Image, radius: int) -> Image.Image:
    mask = Image.new("L", img.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, img.width - 1,
                                            img.height - 1], radius, fill=255)
    out = img.convert("RGBA")
    out.putalpha(mask)
    return out


def _blur_bg(path: Path, w: int, h: int) -> Image.Image:
    img = _cover(Image.open(path).convert("RGB"), w // 4, h // 4)
    img = img.filter(ImageFilter.GaussianBlur(10)).resize((w, h),
                                                          Image.BILINEAR)
    shade = Image.new("RGB", (w, h), (40, 28, 18))
    return Image.blend(img, shade, 0.22)


def _overlay(settings: dict, title: str, w: int, h: int,
             footer: str) -> Image.Image:
    """Statische Ebene: Avatar, Kanalname, Titel oben; Hinweis unten."""
    brand = settings["brand"]
    dark = hex_rgb(brand["colors"]["dark_brown"])
    ov = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    top = round(h * 0.07)
    av = avatar(settings, 150, ring=8)
    ov.alpha_composite(av, (60, top))
    name_f = font(settings, 64)
    d.text((240, top + 22), brand["channel_name"], font=name_f, fill="white",
           stroke_width=6, stroke_fill=dark)
    title_f = font(settings, 50)
    # Titel ggf. auf zwei Zeilen umbrechen
    words, lines, cur = title.split(), [], ""
    for wd in words:
        trial = (cur + " " + wd).strip()
        if d.textlength(trial, font=title_f) <= w - 300 or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = wd
    lines.append(cur)
    y = top + 102
    for line in lines[:2]:
        d.text((240, y), line, font=title_f,
               fill=hex_rgb(brand["colors"]["yellow"]), stroke_width=5,
               stroke_fill=dark)
        y += 60
    foot_f = font(settings, 42)
    tw = d.textlength(footer, font=foot_f)
    d.text(((w - tw) / 2, round(h * 0.765)), footer, font=foot_f,
           fill="white", stroke_width=5, stroke_fill=dark)
    return ov


def render_short(settings: dict, title: str, audio_path: Path,
                 t0: float, t1: float, segments: list[tuple[Path, float, float]],
                 lines: list[dict], out_path: Path, footer: str) -> Path:
    """
    segments: (bildpfad, start, ende) in Zeit des Original-Audios.
    lines: Zeilen-Timings wie aus lyrics_timing (Original-Zeit).
    """
    cfg = settings["shorts"]
    W, H, fps = cfg["width"], cfg["height"], cfg["fps"]
    dur = t1 - t0
    work = out_path.parent
    work.mkdir(parents=True, exist_ok=True)

    # Untertitel auf den Ausschnitt verschieben
    shifted = []
    for ln in lines:
        if ln["end"] <= t0 + 0.2 or ln["start"] >= t1 - 0.2:
            continue
        shifted.append({
            "text": ln["text"],
            "start": max(0.0, ln["start"] - t0),
            "end": min(dur, ln["end"] - t0),
            "words": [{"text": wd["text"], "start": max(0.0, wd["start"] - t0),
                       "end": min(dur, wd["end"] - t0)} for wd in ln["words"]],
        })
    fonts_dir = work / "fonts"
    fonts_dir.mkdir(exist_ok=True)
    font_src = resolve(settings["brand"]["font"])
    if font_src.exists():
        shutil.copy(font_src, fonts_dir / font_src.name)
    # Untertitel oberhalb des Bereichs, den die Apps ueberdecken
    build_ass(shifted, settings, work / "short.ass", size=(W, H),
              font_size=round(W * 0.084), margin_v=round(H * 0.255),
              margin_lr=round(W * 0.09))

    # Bildsegmente (Zeit relativ zum Ausschnitt), Bildausschnitt 5:4
    fg_w, fg_h = W - 80, round((W - 80) * 4 / 5)
    fg_y = round(H * 0.215)
    segs = []
    for k, (p, s, e) in enumerate(segments):
        s, e = max(s, t0) - t0, min(e, t1) - t0
        if e - s <= 0.05:
            continue
        seg = SceneSegment(p, s, e, MOVES[k % len(MOVES)], fg_w, fg_h)
        seg.bg = _blur_bg(p, W, H)
        segs.append(seg)
    if not segs:
        raise ValueError("Keine Bilder im Ausschnitt.")
    segs[0].start, segs[-1].end = 0.0, dur
    overlay = _overlay(settings, title, W, H, footer)
    mask = _rounded(Image.new("RGB", (fg_w, fg_h)), 36).getchannel("A")
    border = Image.new("RGBA", (fg_w + 16, fg_h + 16), (0, 0, 0, 0))
    ImageDraw.Draw(border).rounded_rectangle([0, 0, fg_w + 15, fg_h + 15], 44,
                                             fill=(255, 255, 255, 235))

    def compose(seg, t):
        frame = seg.bg.copy()
        frame.paste(border, ((W - fg_w) // 2 - 8, fg_y - 8), border)
        frame.paste(seg.frame(t), ((W - fg_w) // 2, fg_y), mask)
        return frame

    proc = subprocess.Popen(
        ["ffmpeg", "-y", "-loglevel", "error",
         "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
         "-r", str(fps), "-i", "-",
         "-ss", f"{t0:.3f}", "-t", f"{dur:.3f}", "-i", str(audio_path.resolve()),
         "-filter_complex",
         f"[0:v]ass=short.ass:fontsdir=fonts[v];"
         f"[1:a]afade=t=in:d=0.3,afade=t=out:st={max(0.0, dur - 1.2):.3f}:d=1.2[a]",
         "-map", "[v]", "-map", "[a]",
         "-c:v", "libx264", "-preset", "medium",
         "-crf", str(cfg.get("crf", 23)), "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart",
         "-shortest", out_path.name],
        cwd=work, stdin=subprocess.PIPE, stderr=subprocess.PIPE)

    xf = 0.5
    idx = 0
    try:
        for f in range(int(math.ceil(dur * fps))):
            t = f / fps
            while idx < len(segs) - 1 and t >= segs[idx].end + xf / 2:
                idx += 1
            seg = segs[idx]
            img = compose(seg, t)
            nxt = segs[idx + 1] if idx + 1 < len(segs) else None
            if nxt and t > seg.end - xf / 2:
                a = min(1.0, (t - (seg.end - xf / 2)) / xf)
                img = Image.blend(img, compose(nxt, t), a)
            img = img.convert("RGBA")
            img.alpha_composite(overlay)
            fade = min(1.0, t / 0.3, max(0.0, (dur - t) / 0.5))
            out = img.convert("RGB")
            if fade < 1.0:
                out = Image.blend(Image.new("RGB", (W, H)), out, max(0.0, fade))
            proc.stdin.write(out.tobytes())
        proc.stdin.close()
    except BrokenPipeError:
        pass
    err = proc.stderr.read().decode(errors="ignore")
    if proc.wait() != 0:
        raise RuntimeError(f"ffmpeg (Short) fehlgeschlagen: {err[-600:]}")
    size_mb = out_path.stat().st_size / 1024 / 1024
    print(f"  Short fertig: {out_path.name} ({dur:.0f} s, {size_mb:.1f} MB)")
    return out_path


def short_thumbnail(video: Path, at_sec: float, out_path: Path) -> Path:
    """Standbild aus dem Short als Vorschaubild (JPG, unter 2 MB)."""
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error",
                    "-ss", f"{max(0.0, at_sec):.2f}", "-i", str(video),
                    "-frames:v", "1", "-q:v", "3", str(out_path)], check=True)
    return out_path


def song_short(song: dict, settings: dict, audio_path: Path,
               windows: list[dict], images: dict[int, list[Path]],
               lines: list[dict], work: Path) -> dict:
    """Rendert den Short eines Liedes. Gibt Pfade und Laenge zurueck."""
    cfg = settings["shorts"]
    t0, t1, picked = pick_song_window(windows, cfg["min_sec"], cfg["max_sec"])
    segments = []
    for i in picked:
        paths = images.get(i) or []
        if not paths:
            continue
        w = windows[i]
        part = (w["end"] - w["start"]) / len(paths)
        for j, p in enumerate(paths):
            segments.append((p, w["start"] + j * part,
                             w["start"] + (j + 1) * part))
    # Ein-/Ausblende-Puffer abdecken
    if segments:
        p0, s0, e0 = segments[0]
        segments[0] = (p0, min(s0, t0), e0)
        pl, sl, el = segments[-1]
        segments[-1] = (pl, sl, max(el, t1))
    out = work / f"{song['id']}_short.mp4"
    render_short(settings, song["title"], audio_path, t0, t1, segments,
                 lines, out,
                 footer=f"Full song on {settings['brand']['channel_name']}")
    # Vorschaubild: kurz nach Beginn des Refrains (Text gut sichtbar)
    chorus = next((windows[i] for i in picked
                   if "chorus" in windows[i]["section"]["name"].lower()),
                  windows[picked[0]])
    thumb = short_thumbnail(out, chorus["start"] - t0 + 2.5,
                            work / f"{song['id']}_short.jpg")
    return {"video": out, "thumbnail": thumb, "duration": t1 - t0,
            "width": cfg["width"], "height": cfg["height"],
            "cover_sec": max(0.0, chorus["start"] - t0 + 2.5)}
