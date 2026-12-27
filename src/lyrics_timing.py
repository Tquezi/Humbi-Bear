"""
lyrics_timing.py
----------------
Ordnet jeder Liedzeile und jedem Wort eine Zeit im Audio zu.

- Abschnitts-Zeiten: geplante Dauern, auf die echte Audiolaenge skaliert.
- Wort-Zeiten: aus den Zeitstempeln von ElevenLabs. Die erkannten Woerter
  werden per Textvergleich den eigenen Liedzeilen zugeordnet; fehlende
  Woerter werden zwischen Nachbarn interpoliert.
- Gibt es keine brauchbaren Zeitstempel, werden die Zeilen gleichmaessig
  auf ihren Abschnitt verteilt.
"""

import difflib
import re


def _norm(word: str) -> str:
    return re.sub(r"[^a-z0-9']", "", word.lower()).strip("'")


def section_windows(song: dict, audio_duration: float) -> list[dict]:
    planned = sum(float(s["duration_sec"]) for s in song["sections"])
    scale = audio_duration / planned if planned else 1.0
    t = 0.0
    windows = []
    for s in song["sections"]:
        d = float(s["duration_sec"]) * scale
        windows.append({"section": s, "start": t, "end": t + d})
        t += d
    windows[-1]["end"] = audio_duration
    return windows


def _even_timing(windows: list[dict]) -> list[dict]:
    lines_out = []
    for w in windows:
        lines = w["section"].get("lines", [])
        if not lines:
            continue
        start, end = w["start"] + 0.4, w["end"] - 0.3
        weights = [max(1, len(l.split())) for l in lines]
        total = sum(weights)
        t = start
        for line, wgt in zip(lines, weights):
            dur = (end - start) * wgt / total
            words = line.split()
            step = dur / len(words)
            lines_out.append({
                "text": line,
                "start": t,
                "end": t + dur,
                "words": [{"text": wd, "start": t + i * step,
                           "end": t + (i + 1) * step}
                          for i, wd in enumerate(words)],
            })
            t += dur
    return lines_out


def line_timings(song: dict, windows: list[dict],
                 ts_words: list[dict] | None) -> list[dict]:
    """
    Liefert pro gesungener Zeile:
    {"text", "start", "end", "words": [{"text","start","end"}]}
    """
    # Liedwoerter in Reihenfolge
    lyric = []  # (line_idx, word_text)
    lines = []
    for w in windows:
        for line in w["section"].get("lines", []):
            idx = len(lines)
            lines.append({"text": line, "window": w})
            for wd in line.split():
                lyric.append((idx, wd))

    if not ts_words or not lyric:
        return _even_timing(windows)

    a = [_norm(wd) for _, wd in lyric]
    b = [_norm(w["text"]) for w in ts_words]
    matcher = difflib.SequenceMatcher(a=a, b=b, autojunk=False)
    times: list[tuple[float, float] | None] = [None] * len(lyric)
    for block in matcher.get_matching_blocks():
        for k in range(block.size):
            tw = ts_words[block.b + k]
            times[block.a + k] = (tw["start"], tw["end"])

    matched = sum(1 for t in times if t)
    if matched < 0.5 * len(lyric):
        print(f"  Hinweis: nur {matched}/{len(lyric)} Woerter erkannt, "
              f"verteile Zeilen gleichmaessig.")
        return _even_timing(windows)

    # Luecken interpolieren
    known = [i for i, t in enumerate(times) if t]
    for i, t in enumerate(times):
        if t:
            continue
        prev = max((k for k in known if k < i), default=None)
        nxt = min((k for k in known if k > i), default=None)
        if prev is not None and nxt is not None:
            p_end, n_start = times[prev][1], times[nxt][0]
            span = nxt - prev
            frac0 = (i - prev) / span
            frac1 = (i - prev + 1) / span
            times[i] = (p_end + (n_start - p_end) * frac0 * 0.999,
                        p_end + (n_start - p_end) * frac1 * 0.999)
        elif prev is not None:
            s = times[prev][1] + 0.05 * (i - prev)
            times[i] = (s, s + 0.4)
        else:
            e = times[nxt][0] - 0.05 * (nxt - i)
            times[i] = (max(0.0, e - 0.4), e)

    result = []
    for idx, line in enumerate(lines):
        words = [(wd, times[j]) for j, (li, wd) in enumerate(lyric)
                 if li == idx]
        wlist = []
        last_end = 0.0
        for wd, (s, e) in words:
            s = max(s, last_end)
            e = max(e, s + 0.12)
            wlist.append({"text": wd, "start": s, "end": e})
            last_end = e
        result.append({"text": line["text"], "start": wlist[0]["start"],
                       "end": wlist[-1]["end"], "words": wlist})
    return result


def align_windows(windows: list[dict], lines: list[dict],
                  lead: float = 0.4) -> list[dict]:
    """Abschnittsgrenzen an den echten Gesang anpassen: ein gesungener
    Abschnitt beginnt kurz (lead) vor seiner ersten Liedzeile. Vorher waren
    die Grenzen nur die geplanten Dauern, auf die Audiolaenge skaliert; singt
    der Musikdienst schneller oder wurden Musik-Pausen gekuerzt
    (src/gaps.py), passten Bild und Kapitel nicht mehr zum Gesang.
    lines muss in derselben Reihenfolge wie die Zeilen der Abschnitte sein
    (line_timings). Passt die Zeilenzahl nicht, bleibt alles wie es ist."""
    counts = [len(w["section"].get("lines", [])) for w in windows]
    if not lines or sum(counts) != len(lines):
        return windows
    out = [dict(w) for w in windows]
    idx = 0
    starts: list[float] = []
    sung_end = 0.0                 # Ende der letzten Zeile davor
    for w, n in zip(out, counts):
        if n:
            starts.append(max(0.0, lines[idx]["start"] - lead))
            sung_end = lines[idx + n - 1]["end"]
        else:
            # Instrumental (Intro/Outro): nie mitten in den Gesang davor
            starts.append(max(w["start"], sung_end + 0.3) if idx else
                          w["start"])
        idx += n
    end = out[-1]["end"]
    prev = 0.0
    for i, w in enumerate(out):
        w["start"] = min(max(prev, starts[i]), end - 0.5)
        prev = w["start"]
    out[0]["start"] = 0.0
    for i in range(len(out) - 1):
        out[i]["end"] = max(out[i]["start"] + 0.5, out[i + 1]["start"])
        out[i + 1]["start"] = out[i]["end"]
    out[-1]["end"] = max(end, out[-1]["start"] + 0.5)
    return out
