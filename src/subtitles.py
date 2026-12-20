"""
subtitles.py
------------
Erzeugt Karaoke-Untertitel als ASS-Datei. ffmpeg brennt sie ins Video:
der Text steht gross unten im Bild, das gerade gesungene Wort fuellt
sich pastellgelb.
"""

from pathlib import Path


def _ass_color(hex_rgb: str, alpha: int = 0) -> str:
    h = hex_rgb.lstrip("#")
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H{alpha:02X}{b}{g}{r}".upper()


def _ts(t: float) -> str:
    t = max(0.0, t)
    cs = int(round(t * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _escape(text: str) -> str:
    return text.replace("\\", "").replace("{", "(").replace("}", ")")


def build_ass(lines: list[dict], settings: dict, out_path: Path,
              font_name: str = "Poppins", size: tuple[int, int] | None = None,
              font_size: int | None = None,
              margin_v: int | None = None,
              margin_lr: int | None = None) -> Path:
    """size/font_size/margin_v/margin_lr ueberschreiben die Werte fuer
    andere Formate (z. B. Hochformat-Shorts)."""
    w, h = size or (settings["video"]["width"], settings["video"]["height"])
    colors = settings["brand"]["colors"]
    font_size = font_size or round(h * 0.105)
    outline = max(3, round(font_size * 0.085))
    shadow = max(1, round(font_size * 0.03))
    margin_v = round(h * 0.06) if margin_v is None else margin_v
    margin_lr = round(w * 0.06) if margin_lr is None else margin_lr

    primary = _ass_color(colors["yellow"])       # gesungen (Fuellfarbe)
    secondary = _ass_color("#FFFFFF")            # noch nicht gesungen
    outline_c = _ass_color(colors["dark_brown"])
    back = _ass_color("#000000", alpha=0x90)

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {w}
PlayResY: {h}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Karaoke,{font_name},{font_size},{primary},{secondary},{outline_c},{back},-1,0,0,0,100,100,2,0,1,{outline},{shadow},2,{margin_lr},{margin_lr},{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events = []
    for i, line in enumerate(lines):
        nxt_start = lines[i + 1]["start"] if i + 1 < len(lines) else None
        show_from = max(0.0, line["start"] - 0.35)
        if i > 0:
            # nicht vor dem Ende der vorherigen Zeile einblenden
            show_from = max(show_from, lines[i - 1]["end"] + 0.05)
            show_from = min(show_from, line["start"])
        show_to = line["end"] + 0.6
        if nxt_start is not None:
            show_to = min(show_to, max(line["end"], nxt_start - 0.4))

        parts = []
        cursor = show_from
        for wd in line["words"]:
            gap = wd["start"] - cursor
            if gap > 0.01:
                parts.append(f"{{\\k{int(round(gap * 100))}}}")
            dur = max(1, int(round((wd["end"] - wd["start"]) * 100)))
            parts.append(f"{{\\kf{dur}}}{_escape(wd['text'])} ")
            cursor = wd["end"]
        text = "{\\fad(150,150)}" + "".join(parts).rstrip()
        events.append(f"Dialogue: 0,{_ts(show_from)},{_ts(show_to)},"
                      f"Karaoke,,0,0,0,,{text}")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(header + "\n".join(events) + "\n", encoding="utf-8")
    return out_path
