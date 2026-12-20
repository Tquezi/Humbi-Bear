"""
fast_start.py
-------------
Schneller, ruhiger Anfang fuer Lieder (settings.json -> fast_start,
Standard: aus). Schlaflieder (category lullaby) bleiben immer wie bisher.

Grund: Zuschauer blieben im Schnitt nur 21 von 132 Sekunden. Bisher kamen
3 Sekunden Titelkarte, Gesang erst nach 4 bis 10 Sekunden und ein einziges
Bild bis Sekunde 18.

  - kein Intro-Abschnitt und keine Titelkarte (die Marke steht im Outro)
  - Musikauftrag: "vocals start immediately"; kommt trotzdem ein Vorlauf,
    wird er bis kurz vor das erste gesungene Wort abgeschnitten.
    Abschnitte und Wortzeiten wandern mit, Untertitel bleiben synchron.
  - Bild: sofort Humbi gross mit dem Motiv (das Thumbnail-Bild, das ohnehin
    erzeugt wird), dann alle 3 bis 4 Sekunden eine neue Ansicht, passend zum
    Zeilenanfang: weiche Ueberblendung zu einem anderen Bild oder langsame
    Kamerafahrt im selben Bild. Keine harten Schnitte, keine Blitze.
"""

import copy
import re
import subprocess
from pathlib import Path

from PIL import Image

from .songs import is_lullaby
from .video_assembler import _cover, _ease

DEFAULTS = {"enabled": False, "lead_sec": 0.8, "max_trim_sec": 12.0,
            "until_sec": 20.0, "shot_sec": 3.5}
MIN_SHOT, MAX_SHOT = 2.8, 4.6          # Sekunden je Ansicht
GLIDE_SEC = 1.4                        # Kamerafahrt im selben Bild
VOCAL_STYLE = ("vocals start immediately on the first beat, "
               "no instrumental intro")
NO_INTRO = ["instrumental intro", "long intro"]


def config(settings: dict) -> dict:
    return {**DEFAULTS, **(settings.get("fast_start") or {})}


def active(song: dict, settings: dict) -> bool:
    return bool(config(settings)["enabled"]) and not is_lullaby(song)


def _is_intro(section: dict) -> bool:
    return section["name"].strip().lower() == "intro"


# --------------------------------------------------------------------------
# Lied und Ton
# --------------------------------------------------------------------------

def intro_seconds(song: dict) -> float:
    return sum(float(s["duration_sec"]) for s in song["sections"]
               if _is_intro(s))


def without_intro(song: dict, images: dict[int, list[Path]]
                  ) -> tuple[dict, dict[int, list[Path]]]:
    """Kopie ohne Intro-Abschnitt; der Gesang soll sofort beginnen. Die
    Bilder muessen vorher erzeugt sein (ihre Dateinamen zaehlen das Intro
    mit); hier werden nur die Abschnittsnummern nachgezogen."""
    song = copy.deepcopy(song)
    keep = [i for i, s in enumerate(song["sections"]) if not _is_intro(s)]
    song["sections"] = [song["sections"][i] for i in keep]
    song["music_style"] = list(song.get("music_style", [])) + [VOCAL_STYLE]
    first = song["sections"][0]
    first["extra_styles"] = [VOCAL_STYLE]
    first["negative_styles"] = list(NO_INTRO)
    return song, {n: images[i] for n, i in enumerate(keep) if i in images}


def _norm(word: str) -> str:
    return re.sub(r"[^a-z0-9]", "", word.lower())


def first_vocal(song: dict, words: list[dict] | None) -> float | None:
    """Zeitpunkt des ersten gesungenen Wortes. Nur wenn die Zeitstempel zur
    ersten Liedzeile passen, sonst None (dann wird nichts abgeschnitten)."""
    line = next((s["lines"][0] for s in song["sections"] if s.get("lines")),
                "")
    expected = [_norm(w) for w in line.split()]
    head = [w for w in words or [] if _norm(w["text"])][:2]
    if not head or _norm(head[0]["text"]) not in expected[:2]:
        return None
    if len(head) > 1 and _norm(head[1]["text"]) not in expected[:3]:
        return None
    return float(head[0]["start"])


def trim_point(song: dict, music: dict, settings: dict) -> float:
    """So viele Sekunden Vorlauf koennen weg (0 = nichts). Das Lied bleibt
    mindestens min_duration_sec lang."""
    cfg = config(settings)
    start = first_vocal(song, music.get("words"))
    if start is None:
        return 0.0
    room = music["duration"] - float(settings.get("min_duration_sec", 0))
    cut = min(start - cfg["lead_sec"], cfg["max_trim_sec"], room)
    return round(cut, 3) if cut >= 0.3 else 0.0


def trim_audio(src: Path, dst: Path, cut: float) -> Path:
    """Ton ab cut, mit kurzem weichem Einblenden (kein Knacken)."""
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src),
                    "-af", f"atrim=start={cut:.3f},asetpts=PTS-STARTPTS,"
                    "afade=t=in:d=0.25", "-vn", "-b:a", "192k", str(dst)],
                   check=True)
    return dst


def shift_windows(windows: list[dict], cut: float) -> list[dict]:
    """Abschnittszeiten um cut vorziehen (ein Intro-Fenster faellt weg)."""
    out = [{**w, "start": max(0.0, w["start"] - cut), "end": w["end"] - cut}
           for w in windows
           if not _is_intro(w["section"]) and w["end"] - cut > 0.1]
    if out:
        out[0]["start"] = 0.0
    return out


def shift_lines(lines: list[dict], cut: float) -> list[dict]:
    def move(d: dict) -> dict:
        return {**d, "start": max(0.0, d["start"] - cut),
                "end": max(0.0, d["end"] - cut)}
    return [{**move(ln), "words": [move(w) for w in ln["words"]]}
            for ln in lines if ln["end"] > cut]


# --------------------------------------------------------------------------
# Bild: Ansichten der ersten Sekunden
# --------------------------------------------------------------------------

class CameraSegment:
    """Ein Bild mit langsamer Kamerafahrt. keys: [(zeit, (cx, cy, f))],
    f = Anteil der Bildbreite/-hoehe, alles 0..1."""

    def __init__(self, path: Path, start: float, w: int, h: int):
        self.path, self.start, self.end = path, start, start
        self.w, self.h = w, h
        self.keys: list[tuple[float, tuple]] = []
        self.src = _cover(Image.open(path).convert("RGB"),
                          int(w * 1.3), int(h * 1.3))

    def add(self, start: float, end: float, a: tuple, b: tuple) -> None:
        g = GLIDE_SEC / 2 if self.keys else 0.0
        if self.keys:
            t, view = self.keys[-1]
            self.keys[-1] = (t - g, view)
        self.keys += [(start + g, a), (end, b)]
        self.end = end

    def view(self, t: float) -> tuple:
        if t <= self.keys[0][0]:
            return self.keys[0][1]
        for (t0, a), (t1, b) in zip(self.keys, self.keys[1:]):
            if t <= t1:
                p = _ease((t - t0) / max(0.01, t1 - t0))
                return tuple(x + (y - x) * p for x, y in zip(a, b))
        return self.keys[-1][1]

    def frame(self, t: float) -> Image.Image:
        cx, cy, f = self.view(t)
        sw, sh = self.src.size
        box = ((cx - f / 2) * sw, (cy - f / 2) * sh,
               (cx + f / 2) * sw, (cy + f / 2) * sh)
        return self.src.transform((self.w, self.h), Image.EXTENT, box,
                                  Image.BICUBIC)


def _clamp(cx: float, cy: float, f: float) -> tuple:
    return (min(max(cx, f / 2), 1 - f / 2),
            min(max(cy, f / 2), 1 - f / 2), f)


def _humbi(chars: list[dict]) -> dict | None:
    found = [c for c in chars if c.get("humbi")]
    return max(found, default=None, key=lambda c:
               (c["face"][2] - c["face"][0]) * (c["face"][3] - c["face"][1]))


def close_view(chars: list[dict]) -> tuple:
    """Nahe Ansicht: Humbi gross, Kopf ganz im Bild, moeglichst kein anderes
    Gesicht vom Rand zerschnitten. Ohne erkannte Figuren nur leicht naeher."""
    me = _humbi(chars)
    if me is None:
        return _clamp(0.5, 0.45, 0.86)
    x0, y0, x1, y1 = me["face"]
    others = [c["face"] for c in chars if c is not me]
    best = None
    for step in range(0, 16):
        f = min(0.92, max(0.6, (y1 - y0) * 1.6) + 0.02 * step)
        top = min(max(0.0, y0 - 0.07), 1 - f)
        for k in range(0, 51):
            left = (1 - f) * k / 50
            # Humbis ganzer Kopf (mit etwas Luft) muss hinein
            if left > max(0.0, x0 - 0.03) or left + f < min(1.0, x1 + 0.03):
                continue
            cut = 0
            for a0, b0, a1, b1 in others:
                iw = min(a1, left + f) - max(a0, left)
                ih = min(b1, top + f) - max(b0, top)
                part = max(0.0, iw) * max(0.0, ih) / max(
                    1e-6, (a1 - a0) * (b1 - b0))
                cut += 0.08 < part < 0.97
            cost = cut + f + 0.6 * abs(left + f / 2 - (x0 + x1) / 2)
            if best is None or cost < best[0]:
                best = (cost, (left + f / 2, top + f / 2, f))
    return best[1] if best else _clamp((x0 + x1) / 2, (y0 + y1) / 2, 0.92)


def shot_views(chars: list[dict], close: bool) -> tuple[tuple, tuple]:
    """(Anfang, Ende) der langsamen Bewegung innerhalb einer Ansicht."""
    near = close_view(chars)
    cx, cy, f = near
    if close:
        wide = f + 0.06 if f < 0.9 else min(1.0, f + 0.04)
        return _clamp(cx, cy, wide), near
    return _clamp(0.5, 0.5, 0.98), _clamp((1 + cx) / 3, (1 + cy) / 3,
                                          max(0.9, f))


def shot_times(windows: list[dict], lines: list[dict], until: float,
               shot: float) -> list[float]:
    """Zeitpunkte der Bildwechsel (0 ... mindestens until): an Abschnitts-
    oder Zeilenanfaengen, sonst nach shot Sekunden."""
    total = windows[-1]["end"]
    times = [0.0]
    while times[-1] < until:
        t = times[-1]
        ws = next((w["start"] for w in windows
                   if w["start"] > t + MIN_SHOT - 0.5), total)
        if ws - t <= MAX_SHOT:
            nxt = ws
        elif ws - t < 2 * MIN_SHOT + 0.6:
            nxt = t + (ws - t) / 2
        else:
            cand = [ln["start"] - 0.2 for ln in lines
                    if t + MIN_SHOT <= ln["start"] - 0.2 <= t + MAX_SHOT
                    and ws - (ln["start"] - 0.2) >= MIN_SHOT]
            nxt = min(cand, key=lambda c: abs(c - t - shot),
                      default=t + shot)
        if nxt >= total - 1:
            break
        times.append(nxt)
    return times


def opening_segments(windows: list[dict], images: dict[int, list[Path]],
                     lines: list[dict], hero: Path | None, find_chars,
                     settings: dict) -> list[CameraSegment]:
    """Ansichten der ersten until_sec Sekunden (bis zum Ende des dann
    laufenden Bildes). find_chars(bild) -> Figurenliste wie
    gemini_image.detect_characters (leere Liste = unbekannt)."""
    cfg = config(settings)
    w, h = settings["video"]["width"], settings["video"]["height"]
    times = shot_times(windows, lines, cfg["until_sec"], cfg["shot_sec"])
    segs: list[CameraSegment] = []
    seen: dict[Path, int] = {}
    found: dict[Path, list[dict]] = {}
    last_end, start_close = 0.0, None
    for k, (s, e) in enumerate(zip(times, times[1:])):
        mid = (s + e) / 2
        i = next((n for n, win in enumerate(windows)
                  if win["start"] <= mid < win["end"]), None)
        paths = images.get(i) if i is not None else None
        if not paths:
            break
        win = windows[i]
        part = (win["end"] - win["start"]) / len(paths)
        j = min(len(paths) - 1, int((mid - win["start"]) / part))
        path, last_end = paths[j], win["start"] + (j + 1) * part
        # Das grosse Humbi-Bild zuerst und noch einmal als vierte Ansicht
        if hero and (k == 0 or (k == 3 and i == 0)):
            path = hero
        if path not in found:
            found[path] = find_chars(path) or []
        n = seen.get(path, 0)
        seen[path] = n + 1
        # Szenenbilder: erst ganz, dann nah. Humbi-Bild immer nah; ohne
        # Humbi-Bild beginnt das erste Szenenbild nah.
        if path == hero:
            a, b = shot_views(found[path], close=True)
            if n:
                a, b = b, a
        else:
            if k == 0:
                start_close = path
            a, b = shot_views(found[path],
                              close=(n % 2 == 1) != (path == start_close))
        if not segs or segs[-1].path != path:
            segs.append(CameraSegment(path, s, w, h))
        segs[-1].add(s, e, a, b)
    # Das letzte Bild ruhig bis zum Ende seines Abschnitts weiterlaufen lassen
    if segs and last_end > segs[-1].end + 0.1:
        if segs[-1].path != hero:
            segs[-1].keys.append((last_end, _clamp(0.5, 0.5, 0.96)))
        segs[-1].end = last_end
    return segs


def plan_opening(song: dict, settings: dict, windows: list[dict],
                 images: dict[int, list[Path]], lines: list[dict],
                 work: Path, demo: bool) -> list[CameraSegment] | None:
    """Wie opening_segments, mit Thumbnail-Bild und Figuren-Erkennung.
    Das Thumbnail-Bild wird sonst nach dem Video erzeugt; hier nur frueher,
    es bleibt bei einem Bild. Geht etwas schief: None (Bilder wie bisher,
    nur ohne Titelkarte)."""
    from . import gemini_image
    use_gemini = not demo and str(settings["images"].get(
        "provider", "")).lower() == "gemini"
    hero = None
    if use_gemini:
        try:
            from .thumbnail_generator import generate_thumbnail_image
            hero = generate_thumbnail_image(song, settings,
                                            work / "thumb_base.png")
        except Exception as e:  # noqa: BLE001
            print(f"  Anfangsbild nicht moeglich ({str(e)[:160]}), "
                  "nehme das erste Szenenbild.")

    def find(path: Path) -> list[dict]:
        if not use_gemini:
            return []
        return gemini_image.detect_characters(
            path, settings["images"].get("vision_model"))
    try:
        return opening_segments(windows, images, lines, hero, find,
                                settings) or None
    except Exception as e:  # noqa: BLE001
        print(f"  Schneller Anfang: Ansichten nicht moeglich ({e}), "
              "Bilder wie bisher.")
        return None
