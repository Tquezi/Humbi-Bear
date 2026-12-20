"""
video_assembler.py
------------------
Baut das fertige Video mit Python (Pillow) + ffmpeg:

  Intro-Karte (Baer huepft, Kanalname, Liedtitel)
  -> Szenenbilder mit sanftem Zoom/Schwenk, weiche Ueberblendungen
  -> Outro-Karte
  + gesungenes Lied als Tonspur
  + Karaoke-Untertitel (ASS) eingebrannt

Ist in settings.json "max_file_mb" gesetzt, wird in zwei Durchgaengen so
kodiert, dass die Datei sicher darunter bleibt (Make Free: 5 MB).
"""

import math
import shutil
import subprocess
from pathlib import Path

from PIL import Image

from .brand_assets import make_card
from .config import resolve
from .songs import is_card

# Kamerabewegungen fuer die Szenen (wechseln sich ab)
MOVES = ["zoom_in", "pan_right", "zoom_out", "pan_left"]


def _cover(img: Image.Image, w: int, h: int) -> Image.Image:
    """Bild formatfuellend auf w x h zuschneiden."""
    scale = max(w / img.width, h / img.height)
    nw, nh = math.ceil(img.width * scale), math.ceil(img.height * scale)
    img = img.resize((nw, nh), Image.LANCZOS)
    left, top = (nw - w) // 2, (nh - h) // 2
    return img.crop((left, top, left + w, top + h))


def _ease(p: float) -> float:
    return 0.5 - 0.5 * math.cos(math.pi * min(1.0, max(0.0, p)))


class SceneSegment:
    def __init__(self, image_path: Path, start: float, end: float,
                 move: str, w: int, h: int):
        self.start, self.end, self.move = start, end, move
        self.w, self.h = w, h
        self.margin = 1.14
        src = Image.open(image_path).convert("RGB")
        self.src = _cover(src, int(w * self.margin), int(h * self.margin))

    def frame(self, t: float) -> Image.Image:
        p = _ease((t - self.start) / max(0.01, self.end - self.start))
        sw, sh = self.src.size
        if self.move == "zoom_in":
            f = 1.0 - 0.12 * p
            cx, cy = sw / 2, sh / 2
        elif self.move == "zoom_out":
            f = 0.88 + 0.12 * p
            cx, cy = sw / 2, sh / 2
        else:
            f = 0.9
            bw = sw * f
            span = (sw - bw) / 2
            dx = (-span + 2 * span * p) if self.move == "pan_right" \
                else (span - 2 * span * p)
            cx, cy = sw / 2 + dx, sh / 2
        bw, bh = sw * f, sh * f
        box = (cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2)
        return self.src.transform((self.w, self.h), Image.EXTENT, box,
                                  Image.BILINEAR)


class CardSegment:
    def __init__(self, settings: dict, kind: str, title: str, start: float,
                 end: float, w: int, h: int):
        self.start, self.end = start, end
        self.bg, self.sprite, (self.cx, self.cy) = make_card(
            settings, w, h, kind, title)
        self.h = h

    def frame(self, t: float) -> Image.Image:
        local = t - self.start
        # Baer faellt beim Start sanft herein und huepft dann im Takt
        drop = max(0.0, 1.0 - local / 0.6)
        bounce = abs(math.sin(local * math.pi * 1.2)) * self.h * 0.025
        y_off = -drop * drop * self.h * 0.5 - bounce
        img = self.bg.copy()
        sw, sh = self.sprite.size
        img.paste(self.sprite, (int(self.cx - sw / 2),
                                int(self.cy - sh / 2 + y_off)), self.sprite)
        return img


def build_segments(song: dict, settings: dict, windows: list[dict],
                   images: dict[int, list[Path]],
                   opening: list | None = None) -> list:
    """opening: fertige Segmente fuer den Anfang (src/fast_start.py);
    danach geht es wie gewohnt weiter."""
    w, h = settings["video"]["width"], settings["video"]["height"]
    segs = list(opening or [])
    t_open = segs[-1].end if segs else 0.0
    move_idx = 0
    for i, win in enumerate(windows):
        sec = win["section"]
        if win["end"] <= t_open + 0.05:
            continue
        if is_card(sec):
            kind = sec["name"].strip().lower()
            segs.append(CardSegment(settings, kind, song["title"],
                                    win["start"], win["end"], w, h))
            continue
        paths = images.get(i)
        if not paths:
            continue
        part = (win["end"] - win["start"]) / len(paths)
        for j, p in enumerate(paths):
            s = win["start"] + j * part
            e = s + part
            if e <= t_open + 0.05:
                continue
            s = max(s, t_open)
            # gleiches Bild direkt hintereinander -> ein langer Abschnitt
            if segs and isinstance(segs[-1], SceneSegment) \
                    and getattr(segs[-1], "path", None) == p:
                segs[-1].end = e
                continue
            seg = SceneSegment(p, s, e, MOVES[move_idx % len(MOVES)], w, h)
            seg.path = p
            segs.append(seg)
            move_idx += 1
    # Luecken schliessen (z. B. Abschnitt ohne Bild)
    for a, b in zip(segs, segs[1:]):
        if a.end != b.start:
            a.end = b.start = (a.end + b.start) / 2
    if segs:
        segs[0].start = 0.0
        segs[-1].end = windows[-1]["end"]
    return segs


def _render_frames(segs: list, duration: float, fps: int, xfade: float,
                   fade_in: float = 0.4):
    n_frames = int(math.ceil(duration * fps))
    idx = 0
    half = xfade / 2
    for f in range(n_frames):
        t = f / fps
        while idx < len(segs) - 1 and t >= segs[idx].end + half:
            idx += 1
        seg = segs[idx]
        img = seg.frame(t)
        nxt = segs[idx + 1] if idx + 1 < len(segs) else None
        if nxt and t > seg.end - half:
            a = (t - (seg.end - half)) / xfade
            img = Image.blend(img, nxt.frame(t), min(1.0, a))
        # Ein- und Ausblenden
        fade = min(1.0, t / fade_in if fade_in else 1.0,
                   max(0.0, (duration - t) / 0.8))
        if fade < 1.0:
            img = Image.blend(Image.new("RGB", img.size, (0, 0, 0)), img,
                              max(0.0, fade))
        yield img.tobytes()


def _run(cmd: list[str], cwd: Path | None = None, stdin=None):
    return subprocess.run(cmd, cwd=cwd, input=stdin, check=True,
                          capture_output=True)


def render_video(song: dict, settings: dict, audio_path: Path,
                 duration: float, windows: list[dict],
                 images: dict[int, list[Path]], ass_path: Path,
                 out_path: Path, opening: list | None = None,
                 fade_in: float = 0.4) -> Path:
    v = settings["video"]
    w, h, fps = v["width"], v["height"], v["fps"]
    work = out_path.parent
    work.mkdir(parents=True, exist_ok=True)

    # Schrift fuer die Untertitel neben die ASS-Datei legen (Windows-sichere
    # relative Pfade fuer den ffmpeg-Filter)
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

    segs = build_segments(song, settings, windows, images, opening)
    intermediate = work / "intermediate.mp4"
    print(f"  Rendere {int(duration * fps)} Bilder ({w}x{h}, {fps} fps)...")
    proc = subprocess.Popen(
        ["ffmpeg", "-y", "-loglevel", "error",
         "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}",
         "-r", str(fps), "-i", "-",
         "-i", str(audio_path.resolve()),
         "-vf", f"ass={ass_name}:fontsdir=fonts",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "14",
         "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
         "-shortest", intermediate.name],
        cwd=work, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        for frame in _render_frames(segs, duration, fps, v["crossfade_sec"],
                                    fade_in):
            proc.stdin.write(frame)
        proc.stdin.close()
    except BrokenPipeError:
        pass
    err = proc.stderr.read().decode(errors="ignore")
    if proc.wait() != 0:
        raise RuntimeError(f"ffmpeg (Rendern) fehlgeschlagen: {err[-800:]}")

    _final_encode(intermediate, out_path, duration, v)
    intermediate.unlink(missing_ok=True)
    size_mb = out_path.stat().st_size / 1024 / 1024
    print(f"  Video fertig: {out_path.name} ({size_mb:.1f} MB)")
    return out_path


def _final_encode(src: Path, dst: Path, duration: float, v: dict) -> None:
    audio_k = int(v.get("audio_kbps", 128))
    max_mb = v.get("max_file_mb")
    common_out = ["-c:a", "aac", "-b:a", f"{audio_k}k",
                  "-movflags", "+faststart", "-pix_fmt", "yuv420p"]
    # Normalfall: feste Qualitaet (CRF). Nur wenn die Datei groesser als
    # max_file_mb wird, wird in zwei Durchgaengen auf die Grenze kodiert.
    _run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src),
          "-c:v", "libx264", "-preset", "medium",
          "-crf", str(v.get("crf", 22)), *common_out, str(dst)])
    if not max_mb or dst.stat().st_size / 1024 / 1024 <= max_mb:
        return

    budget_kbit = max_mb * 8 * 1024 * 0.94           # 6 % Reserve
    video_k = int(budget_kbit / duration - audio_k)
    for attempt in range(3):
        if video_k < 120:
            raise RuntimeError("max_file_mb ist zu klein fuer diese Laenge.")
        passlog = str(dst.parent / "ffpass")
        _run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src),
              "-c:v", "libx264", "-preset", "slow", "-b:v", f"{video_k}k",
              "-pass", "1", "-passlogfile", passlog, "-an", "-f", "null",
              "-"])
        _run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src),
              "-c:v", "libx264", "-preset", "slow", "-b:v", f"{video_k}k",
              "-maxrate", f"{int(video_k * 1.6)}k",
              "-bufsize", f"{int(video_k * 3)}k",
              "-pass", "2", "-passlogfile", passlog, *common_out, str(dst)])
        size_mb = dst.stat().st_size / 1024 / 1024
        if size_mb <= max_mb:
            break
        video_k = int(video_k * max_mb / size_mb * 0.95)
    for f in dst.parent.glob("ffpass*"):
        f.unlink(missing_ok=True)
