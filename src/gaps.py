"""
gaps.py
-------
Lange Musik-Pausen ohne Gesang mitten im Lied kuerzen (settings.json ->
music.max_gap_sec / keep_gap_sec).

Grund: In der Probe von "Twinkle Twinkle Little Star" (9.12.2026) lief bei
1:03 zwoelf Sekunden nur Musik, weil der Musikdienst einen zu lang geplanten
Abschnitt mit Instrumental aufgefuellt hat. Kleine Kinder springen dabei ab.

Ablauf: Aus den Wort-Zeitstempeln werden Luecken zwischen zwei gesungenen
Woertern gesucht, die laenger als max_gap_sec sind. Von jeder solchen Luecke
bleiben keep_gap_sec stehen (halb am Anfang, halb am Ende, mit kurzer
Ueberblendung), der Rest wird herausgeschnitten. Alle spaeteren
Wortzeiten ruecken entsprechend nach vorn, die Untertitel bleiben synchron.
Das Lied wird dabei nie kuerzer als min_duration_sec. Vorlauf vor dem ersten
Wort und Ausklang nach dem letzten Wort bleiben unberuehrt (der Vorlauf ist
Sache von fast_start.py).
"""

import subprocess
from pathlib import Path

DEFAULT_MAX_GAP = 4.0
DEFAULT_KEEP_GAP = 1.6
FADE = 0.12


def find_cuts(words: list[dict], duration: float, max_gap: float,
              keep: float, min_total: float) -> list[tuple[float, float]]:
    """Bereiche (start, end), die herausgeschnitten werden, groesste Luecke
    zuerst bedient, solange das Lied mindestens min_total lang bleibt."""
    ws = sorted((w for w in words or [] if w.get("text", "").strip()),
                key=lambda w: float(w["start"]))
    cands = []
    for a, b in zip(ws, ws[1:]):
        gap = float(b["start"]) - float(a["end"])
        if gap > max_gap:
            start = float(a["end"]) + keep / 2
            end = float(b["start"]) - keep / 2
            if end - start > 0.3:
                cands.append((start, end))
    room = duration - min_total
    cuts = []
    for start, end in sorted(cands, key=lambda c: c[0] - c[1]):
        length = end - start
        if room <= 0.3:
            break
        if length > room:
            # nur so viel wie erlaubt, mittig in der Luecke
            mid = (start + end) / 2
            start, end = mid - room / 2, mid + room / 2
            length = room
        cuts.append((start, end))
        room -= length
    return sorted(cuts)


def remap(t: float, cuts: list[tuple[float, float]]) -> float:
    """Zeit im alten Ton -> Zeit im gekuerzten Ton."""
    shift = 0.0
    for start, end in cuts:
        if t >= end:
            shift += end - start
        elif t > start:
            return start - shift
    return t - shift


def cut_audio(src: Path, dst: Path, cuts: list[tuple[float, float]],
              duration: float) -> Path:
    """Behaelt alles ausser den cuts, mit kurzen Ueberblendungen."""
    keep, t = [], 0.0
    for start, end in cuts:
        keep.append((t, start))
        t = end
    keep.append((t, duration))
    parts, labels = [], []
    for i, (a, b) in enumerate(keep):
        fades = []
        if i > 0:
            fades.append(f"afade=t=in:d={FADE}")
        if i < len(keep) - 1:
            fades.append(f"afade=t=out:st={max(0.0, b - a - FADE):.3f}:d={FADE}")
        chain = f"[0:a]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS"
        if fades:
            chain += "," + ",".join(fades)
        parts.append(f"{chain}[p{i}]")
        labels.append(f"[p{i}]")
    graph = ";".join(parts) + ";" + "".join(labels) + \
        f"concat=n={len(keep)}:v=0:a=1[out]"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src),
                    "-filter_complex", graph, "-map", "[out]", "-vn",
                    "-b:a", "192k", str(dst)], check=True)
    return dst


def close_gaps(music: dict, settings: dict, work: Path,
               reserve: float = 0.0) -> dict:
    """music = {"audio_path", "duration", "words"} -> gleiche Form, ohne
    lange Musik-Pausen. Ohne Wortzeiten oder ohne lange Luecke unveraendert.
    reserve = Sekunden, die danach noch am Anfang wegkommen (schneller
    Start, fast_start.py hat Vorrang): so viel bleibt zusaetzlich stehen."""
    cfg = settings.get("music") or {}
    max_gap = float(cfg.get("max_gap_sec", DEFAULT_MAX_GAP))
    if max_gap <= 0 or not music.get("words"):
        return music
    keep = float(cfg.get("keep_gap_sec", DEFAULT_KEEP_GAP))
    cuts = find_cuts(music["words"], music["duration"], max_gap, keep,
                     float(settings.get("min_duration_sec", 0))
                     + max(0.0, reserve))
    if not cuts:
        return music
    removed = sum(b - a for a, b in cuts)
    print(f"  Musik-Pausen gekuerzt: {len(cuts)} Stelle(n), "
          f"{removed:.1f} s ("
          + ", ".join(f"bei {a:.0f} s" for a, _ in cuts) + ")")
    dst = cut_audio(music["audio_path"], work / "song_nogaps.mp3", cuts,
                    music["duration"])
    words = [{**w, "start": remap(float(w["start"]), cuts),
              "end": remap(float(w["end"]), cuts)} for w in music["words"]]
    from .music_generator import audio_duration
    return {**music, "audio_path": dst, "duration": audio_duration(dst),
            "words": words, "gap_cuts": cuts}
