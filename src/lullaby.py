"""
lullaby.py
----------
Woechentliches Schlaflied-Video (Sonntag 17:00 UTC, 60-90 Minuten) aus den
ruhigen Liedern im Lieder-Archiv (GitHub-Release song-library).

Fuer den Abend gebaut, nicht aus den Lied-Videos zusammengeschnitten:
  - Ton: nur der Ton der Lieder, etwas leiser und gleich laut gemacht
    (loudnorm), jedes Lied blendet weich ein und aus, dazwischen kurze Stille.
  - Bild: eine ruhige, dunkle Abend-Szene (Gemini, ein Bild pro Video,
    zugleich Thumbnail) als Standbild, etwas abgedunkelt. Zwischen den
    Liedern blendet das Bild langsam ueber Schwarz zur naechsten Szene
    (fruehere Abend-Szenen aus assets/lullaby/scenes wechseln sich ab).
    Keine Untertitel, keine Bewegung, keine hellen Blitze.
  - Jedes Lied hoechstens max_repeats-mal pro Video (jede Runde in
    anderer Reihenfolge, nie dasselbe Lied zweimal direkt hintereinander).
    Gibt es zu wenige verschiedene ruhige Lieder (min_songs) oder reicht
    die Laenge nicht, faellt das Video diese Woche aus (klare Log-Zeile),
    statt wenige Lieder immer wieder zu wiederholen.
  - Doppelt-Schutz: siehe src/weekly.py (nie dieselbe Liste zweimal).

Einstellungen: config/settings.json -> lullaby
  calm_words / busy_words   Woerter fuer die Ruhe-Wertung (Musikstil zaehlt
                            doppelt, Titel/Tags/Lernziel einfach)
  min_score     ab dieser Wertung gilt ein Lied als ruhig
  include / exclude  Song-IDs, die immer / nie dabei sind
                Lieder mit "category": "lullaby" sind immer ruhig.
  min_songs     mindestens so viele verschiedene veroeffentlichte ruhige
                Lieder (Owner-Regel: 10), sonst Sonntag aussetzen
  max_repeats   jedes Lied hoechstens so oft pro Video (Owner-Regel: 2);
                reicht das nicht fuer min_min Minuten, Sonntag aussetzen
  target_min, min_min, max_min  Laenge in Minuten
  audio_kbps    Ton-Bitrate (bestimmt die Dateigroesse fast allein)
  require_new_song  true = mindestens ein Lied, das im letzten
                Schlaflied-Video fehlte (sonst Woche aussetzen)
"""

import json
import random
import re
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter

from . import compilation as comp
from . import make_uploader as mu
from . import songs as songlib
from . import weekly
from .config import resolve

W, H, FPS = 1280, 720, 25
GAP_SEC = 2.5          # Stille zwischen zwei Liedern
FADE_IN, FADE_OUT = 2.0, 4.0


def _cfg(settings: dict) -> dict:
    return weekly.cfg(settings, "lullaby")


# --------------------------------------------------------------------------
# Ruhige Lieder finden
# --------------------------------------------------------------------------

def _count(words: list[str], text: str) -> int:
    return sum(1 for w in words or [] if re.search(re.escape(w.lower()), text))


def calm_score(song: dict, cfg: dict) -> int:
    style = " ".join(song.get("music_style", [])).lower()
    text = " ".join([song.get("title", ""), song.get("learning_goal", ""),
                     " ".join(song.get("tags", []))]).lower()
    calm, busy = cfg.get("calm_words", []), cfg.get("busy_words", [])
    return (2 * _count(calm, style) + _count(calm, text)
            - 2 * _count(busy, style) - _count(busy, text))


def calm_pool(settings: dict, catalog: list[dict], available: set[str]
              ) -> list[tuple[int, dict]]:
    """[(Wertung, Lied)], ruhigstes zuletzt."""
    cfg = _cfg(settings)
    inc, exc = set(cfg.get("include") or []), set(cfg.get("exclude") or [])
    out = []
    for s in catalog:
        if s["id"] not in available or s["id"] in exc:
            continue
        sc = calm_score(s, cfg)
        if (s["id"] in inc or songlib.is_lullaby(s)
                or sc >= int(cfg.get("min_score", 5))):
            out.append((sc, s))
    out.sort(key=lambda x: (x[0], x[1]["id"]))
    return out


def sequence(pool: list[tuple[int, dict]], durations: dict[str, float],
             target: float, max_sec: float, seed: int,
             max_repeats: int = 2) -> list[dict]:
    """Reihenfolge: Runde fuer Runde alle ruhigen Lieder, jede Runde anders
    gemischt, das ruhigste Lied steht am Ende jeder Runde. Kein Lied zweimal
    direkt hintereinander, hoechstens max_repeats Runden (= jedes Lied
    hoechstens max_repeats-mal)."""
    rng = random.Random(seed)
    songs = [s for _, s in pool]
    calmest, rest = songs[-1], songs[:-1]
    seq, total, rounds = [], 0.0, 0
    while total < target and rounds < max(1, max_repeats):
        rounds += 1
        r = rest[:]
        rng.shuffle(r)
        rnd = r + [calmest]
        if seq and rnd[0]["id"] == seq[-1]["id"] and len(rnd) > 1:
            rnd[0], rnd[1] = rnd[1], rnd[0]
        for s in rnd:
            d = durations[s["id"]] + GAP_SEC
            if total + d > max_sec:
                return seq
            seq.append(s)
            total += d
            if total >= target and s is calmest:
                break
    return seq


# --------------------------------------------------------------------------
# Bilder
# --------------------------------------------------------------------------

def scene_prompt(n: int) -> str:
    from .image_generator import GEMINI_MASCOT
    ideas = [
        "Humbi lies snugly in his little bed under a soft blanket, eyes "
        "closed, sleeping peacefully with a small teddy in his arms. A round "
        "window shows a calm crescent moon and a few soft stars.",
        "Humbi sleeps curled up on a soft cushion in a cozy wooden room, a "
        "tiny warm night light glows softly on the shelf, the window shows a "
        "quiet starry night sky.",
        "Humbi sits sleepily at the window in his pyjamas, yawning softly, "
        "looking at a big gentle full moon over a quiet meadow with "
        "fireflies.",
        "Humbi sleeps in a small hammock under a big old oak tree at night, "
        "the sky full of soft twinkling stars, a gentle moon above the hills.",
    ]
    return (
        "Create an image. A calm bedtime illustration for a toddler lullaby "
        f"video: {ideas[n % len(ideas)]} The little bear cub is the one with "
        "headphones from the attached reference image; keep his face, fur "
        f"colour and headphones exactly the same ({GEMINI_MASCOT}). Mood: "
        "very calm, sleepy and safe. Colours: soft deep night blues and "
        "gentle purples with a little warm amber light, low contrast, no "
        "bright white areas, no glowing sun, no lightning, no sparkle "
        "bursts. Soft 2D children's book illustration with clean brown "
        "outlines and soft shading. Composition: the bear in the right half, "
        "the upper-left area is calm night sky or wall with nothing "
        "important. Wide 16:9, the illustration fills the whole frame, no "
        "border. Child-friendly, nothing scary. Absolutely no text: no "
        "words, no letters, no numbers, no logos, no watermark.")


def scene_dir(settings: dict) -> Path:
    return resolve(_cfg(settings).get("scenes_dir", "assets/lullaby/scenes"))


def new_scene(settings: dict, key: str, n: int) -> Path | None:
    """Ein neues Gemini-Abendbild pro Video (im Repo gespeichert, damit
    spaetere Videos es als Abwechslung nutzen, ohne neue Kosten)."""
    out = scene_dir(settings) / f"{key}.png"
    if out.exists():
        return out
    try:
        return comp.gemini_scene(scene_prompt(n), settings, out)
    except Exception as e:  # noqa: BLE001
        print(f"  Abend-Szene (Gemini) fehlgeschlagen: {str(e)[:200]}")
        return None


def fallback_scene(settings: dict, out: Path) -> Path:
    """Ohne Gemini: dunkler Verlauf mit Mond und Sternen."""
    img = Image.new("RGB", (W, H))
    d = ImageDraw.Draw(img)
    for y in range(H):
        t = y / H
        d.line([(0, y), (W, y)], fill=(int(20 + 25 * t), int(26 + 30 * t),
                                       int(62 + 30 * t)))
    rng = random.Random(7)
    for _ in range(70):
        x, y, r = rng.randrange(W), rng.randrange(int(H * 0.7)), rng.choice(
            (1, 1, 2))
        d.ellipse([x - r, y - r, x + r, y + r], fill=(200, 200, 170))
    d.ellipse([930, 90, 1090, 250], fill=(236, 222, 160))
    d.ellipse([975, 70, 1135, 230], fill=(26, 34, 72))
    img.save(out)
    return out


def calm_frame(src: Path, out: Path, dim: float) -> Path:
    img = Image.open(src).convert("RGB")
    s = max(W / img.width, H / img.height)
    img = img.resize((round(img.width * s), round(img.height * s)),
                     Image.LANCZOS)
    x, y = (img.width - W) // 2, (img.height - H) // 2
    img = img.crop((x, y, x + W, y + H))
    img = ImageEnhance.Brightness(img).enhance(dim)
    img = ImageEnhance.Color(img).enhance(0.9)
    # weiche Vignette
    mask = Image.new("L", (W, H), 0)
    ImageDraw.Draw(mask).ellipse([-W * 0.15, -H * 0.2, W * 1.15, H * 1.2],
                                 fill=255)
    mask = mask.filter(ImageFilter.GaussianBlur(120))
    dark = ImageEnhance.Brightness(img).enhance(0.6)
    Image.composite(img, dark, mask).save(out)
    return out


# --------------------------------------------------------------------------
# Ton und Bild bauen
# --------------------------------------------------------------------------

def calm_audio(video: Path, out: Path, duration: float, cfg: dict) -> float:
    """Ton des Liedes: gleich laut (leiser als die Lied-Videos), weich ein-
    und ausgeblendet, danach GAP_SEC Stille. Gibt die Laenge zurueck."""
    lufs = float(cfg.get("loudness_lufs", -20))
    st = max(0.0, duration - FADE_OUT)
    af = (f"loudnorm=I={lufs}:TP=-3:LRA=7,"
          f"afade=t=in:st=0:d={FADE_IN},afade=t=out:st={st:.2f}:d={FADE_OUT},"
          f"apad=pad_dur={GAP_SEC}")
    comp._ffmpeg(["ffmpeg", "-y", "-loglevel", "error", "-i", str(video),
                  "-vn", "-af", af, "-t", f"{duration + GAP_SEC:.3f}",
                  "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le", str(out)])
    return comp._duration(out)


def still_segment(frame: Path, seconds: float, out: Path) -> Path:
    """Standbild mit langsamer Blende aus/zu Schwarz (kein Blitz)."""
    fo = max(0.0, seconds - 2.5)
    comp._ffmpeg(["ffmpeg", "-y", "-loglevel", "error", "-loop", "1",
                  "-framerate", str(FPS), "-i", str(frame),
                  "-t", f"{seconds:.3f}",
                  "-vf", f"fade=t=in:st=0:d=2,fade=t=out:st={fo:.2f}:d=2.5,"
                         "format=yuv420p",
                  "-c:v", "libx264", "-preset", "medium",
                  # ein Schluesselbild pro Lied: das Standbild kostet dann
                  # fast nichts (ca. 6 MB statt 90 MB pro Stunde)
                  "-tune", "stillimage", "-crf", "28",
                  "-g", str(int(seconds * FPS) + 1),
                  "-r", str(FPS), str(out)])
    return out


def lullaby_meta(seq: list[dict], durs: list[float], settings: dict,
                 state: dict) -> dict:
    cfg = _cfg(settings)
    channel = settings["brand"]["channel_name"]
    total = sum(durs)
    minutes = max(1, round(total / 60))
    vol = 1 + len(weekly.history(state, "lullaby"))
    length = "1 Hour" if minutes < 75 else f"{minutes} Minutes"
    title = (cfg.get("title") or f"Bedtime Songs with {channel}")
    title += (f" Vol. {vol}" if vol > 1 else "") + f" | {length} of Calm " \
        "Lullabies"
    t, chapters = 0.0, []
    for s, d in zip(seq, durs):
        chapters.append(f"{comp._mmss(t)} {s['title']}")
        t += d
    distinct = len({s["id"] for s in seq})
    parts = [
        (cfg.get("intro") or "").replace("{minutes}", str(minutes))
        .replace("{songs}", str(distinct))
        or f"{minutes} minutes of calm bedtime songs with Humbi.",
        "Songs in this video:\n" + "\n".join(chapters),
        f"A calm bedtime video from {channel} every Sunday, a long "
        "sing-along mix every Saturday and a new song every day.",
        "Songs, pictures and music were created with the help of AI tools "
        f"and checked and put together by the {channel} team.",
        cfg.get("hashtags") or "#lullaby #bedtimesongs #humbibear",
    ]
    up = settings["upload"]
    meta = {"title": title[:100],
            "description": "\n\n".join(parts).replace("<", "")
            .replace(">", "")[:4900],
            "tags": list(cfg.get("tags") or ["lullaby", "bedtime songs",
                                             "songs for toddlers",
                                             "humbi bear"]),
            "category_id": up["category_id"],
            "made_for_kids": up["made_for_kids"],
            "contains_synthetic_media": up["contains_synthetic_media"],
            "privacy_status": up["privacy_status"],
            "default_language": "en"}
    if cfg.get("playlist_id"):
        meta["playlist_id"] = cfg["playlist_id"]
    return meta


def pick_style(pool: list[tuple[int, dict]], need: int, state: dict,
               settings: dict) -> tuple[list[tuple[int, dict]], str]:
    """Owner-Regel 3.12.2026: alte Lieder (OpenAI-Bilder) und neue Lieder
    (Gemini-Bilder) nie in einem Video mischen. Neue zuerst, sobald es
    genug ruhige neue Lieder gibt, sonst nur alte."""
    groups = weekly.by_style(pool, state, settings, key=lambda x: x[1])
    for style in weekly.STYLES:
        if len(groups[style]) >= need:
            return groups[style], style
    style = max(weekly.STYLES, key=lambda st: len(groups[st]))
    return groups[style], style


LAST_SKIP = ""


def _skip(reason: str) -> None:
    """Eine klare Log-Zeile, warum diesen Sonntag kein Schlaflied-Video
    kommt (auch fuer das Protokoll in published.json)."""
    global LAST_SKIP
    LAST_SKIP = reason
    print(f"Schlaflied-Video diese Woche AUSGESETZT: {reason}")
    return None


def build(settings: dict, state: dict, catalog: list[dict], out_dir: Path,
          tag: str = "") -> dict | None:
    """Baut das Schlaflied-Video (ohne Upload). None = diese Woche keines."""
    global LAST_SKIP
    LAST_SKIP = ""
    cfg = _cfg(settings)
    rel = comp._library()
    pool = calm_pool(settings, catalog, comp.library_ids(rel))
    need = int(cfg.get("min_songs", 10))
    reps = int(cfg.get("max_repeats", 2))
    pool, style = pick_style(pool, need, state, settings)
    print(f"\n=== Schlaflied-Video ({style}): {len(pool)} ruhige Lieder: "
          + ", ".join(f"{s['id']} ({sc})" for sc, s in pool) + " ===")
    if len(pool) < need:
        return _skip(f"nur {len(pool)} verschiedene veroeffentlichte ruhige "
                     f"Lieder im Stil {style}, mindestens {need} pro Stil "
                     "noetig (Owner-Regel: nichts soll sich wiederholen)")
    now = datetime.now(timezone.utc)
    key = f"{now.isocalendar()[0]}-w{now.isocalendar()[1]:02d}"
    work = out_dir / f"lullaby-{key}{tag}"
    work.mkdir(parents=True, exist_ok=True)

    # Ton jedes ruhigen Liedes einmal vorbereiten
    audio, durs = {}, {}
    for _, s in pool:
        v = mu.download_asset(rel, f"{s['id']}.mp4", work / f"{s['id']}.mp4")
        d = comp._duration(v)
        audio[s["id"]] = work / f"{s['id']}.wav"
        durs[s["id"]] = calm_audio(v, audio[s["id"]], d, cfg) - GAP_SEC
        v.unlink(missing_ok=True)

    target = float(cfg.get("target_min", 62)) * 60
    min_sec = float(cfg.get("min_min", 60)) * 60
    max_sec = float(cfg.get("max_min", 90)) * 60
    possible = reps * sum(d + GAP_SEC for d in durs.values())
    if possible < min_sec:
        return _skip(f"{len(pool)} ruhige Lieder je hoechstens {reps}x "
                     f"ergeben nur {possible / 60:.0f} Minuten, mindestens "
                     f"{min_sec / 60:.0f} noetig")
    seq, seed = [], weekly.week_seed(now)
    for attempt in range(30):
        seq = sequence(pool, durs, target, max_sec, seed + attempt, reps)
        total = sum(durs[s["id"]] + GAP_SEC for s in seq)
        dup = weekly.duplicate_problem("lullaby", [s["id"] for s in seq],
                                       state, settings)
        if total >= min_sec and not dup:
            break
        if dup and "kein neues" in dup:
            return _skip(dup)
    else:
        return _skip("keine neue Reihenfolge mit mindestens "
                     f"{min_sec / 60:.0f} Minuten gefunden")

    # Bilder: neue Abend-Szene (auch Thumbnail) + fruehere zur Abwechslung
    n_prev = len(weekly.history(state, "lullaby"))
    newest = new_scene(settings, key, n_prev)
    scenes = sorted(p for p in scene_dir(settings).glob("*.png")
                    if p != newest) if scene_dir(settings).is_dir() else []
    scenes = ([newest] if newest else []) + scenes[::-1][:5]
    if not scenes:
        scenes = [fallback_scene(settings, work / "fallback_scene.png")]
    frames = [calm_frame(p, work / f"frame_{i}.png",
                         float(cfg.get("dim", 0.85)))
              for i, p in enumerate(scenes)]

    # Segmente: Standbild pro Lied (gleiches Lied + gleiche Szene nur einmal
    # kodiert), dann alles ohne Neukodierung aneinanderhaengen
    segs, wavs, seg_cache = [], [], {}
    for i, s in enumerate(seq):
        f = frames[i % len(frames)]
        k = (s["id"], f.name)
        if k not in seg_cache:
            seg_cache[k] = still_segment(
                f, durs[s["id"]] + GAP_SEC,
                work / f"seg_{len(seg_cache):02d}.mp4")
        segs.append(seg_cache[k])
        wavs.append(audio[s["id"]])
    vlist = comp.concat_list(segs, work / "video.txt")
    alist = comp.concat_list(wavs, work / "audio.txt")
    out = work / f"lullaby-{key}.mp4"
    max_mb = float(cfg.get("max_file_mb", 92))
    audio_k = int(cfg.get("audio_kbps", 96))
    for _ in range(3):
        comp._ffmpeg(["ffmpeg", "-y", "-loglevel", "error",
                      "-f", "concat", "-safe", "0", "-i", str(vlist),
                      "-f", "concat", "-safe", "0", "-i", str(alist),
                      "-map", "0:v", "-map", "1:a", "-c:v", "copy",
                      "-c:a", "aac", "-b:a", f"{audio_k}k", "-shortest",
                      "-movflags", "+faststart", str(out)])
        mb = out.stat().st_size / 1024 / 1024
        if mb <= max_mb:
            break
        audio_k = int(audio_k * max_mb / mb * 0.9)
        print(f"  {mb:.0f} MB zu gross, Ton mit {audio_k} kbit/s...")
    else:
        raise RuntimeError(f"Schlaflied-Video bleibt ueber {max_mb:.0f} MB.")
    seq_durs = [durs[s["id"]] + GAP_SEC for s in seq]
    meta = lullaby_meta(seq, seq_durs, settings, state)
    minutes = max(1, round(sum(seq_durs) / 60))
    text = cfg.get("thumb_text") or ("1 Hour Bedtime Songs" if minutes < 75
                                     else "Bedtime Songs")
    thumb = comp.long_thumbnail(scenes[0], text, settings,
                                work / f"lullaby-{key}.jpg", [], minutes)
    (work / "youtube.json").write_text(
        json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    for p in list(audio.values()) + list(seg_cache.values()):
        p.unlink(missing_ok=True)
    for p in (vlist, alist):
        p.unlink(missing_ok=True)
    print(f"  {meta['title']} ({comp._mmss(sum(seq_durs))}, {len(seq)} "
          f"Lieder, {len(pool)} verschiedene, {mb:.0f} MB)")
    return {"video": out, "thumb": thumb, "meta": meta, "work": work,
            "songs": [s["id"] for s in seq], "key": key, "image_style": style,
            "scene": str(scenes[0])}


def run_weekly(settings: dict, state: dict, catalog: list[dict],
               out_dir: Path) -> bool:
    try:
        res = build(settings, state, catalog, out_dir)
    except Exception as e:  # noqa: BLE001
        weekly.log_attempt(state, "lullaby", "error", str(e))
        songlib.save_state(state)
        raise
    if not res:
        weekly.log_attempt(state, "lullaby", "skipped",
                           LAST_SKIP or "zu wenige ruhige Lieder")
        songlib.save_state(state)
        fallback = bool(_cfg(settings).get("fallback_compilation", True))
        _hint_more_calm_songs(LAST_SKIP, fallback)
        if fallback:
            # Owner-Regel 5.12.2026: statt des Schlaflied-Videos ein zweites
            # Sammelvideo (anderes Thema als samstags), src/compilation.py
            print("Stattdessen: Sonntags-Sammelvideo (30-45 Minuten).")
            return comp.run_sunday(settings, state, catalog, out_dir)
        return False
    weekly.log_attempt(state, "lullaby", "built", res["meta"]["title"])
    return comp.upload_long("lullaby", res["video"], res["thumb"],
                            res["meta"], res["songs"], state,
                            {"key": res["key"],
                             "image_style": res["image_style"]},
                            f"lullaby-{res['key']}")


def _hint_more_calm_songs(reason: str = "", fallback: bool = False) -> None:
    try:
        from . import telegram_sender as tg
        if tg.enabled():
            tg.send_message("Schlaflied-Video diese Woche ausgesetzt: "
                            + (reason or "zu wenige ruhige Lieder oder "
                               "keine neue Zusammenstellung") + ". Neue "
                            "Schlaflieder (category lullaby) laufen "
                            "abwechselnd mit den normalen Liedern."
                            + (" Stattdessen kommt heute ein zweites "
                               "Sammelvideo." if fallback else ""))
    except Exception:  # noqa: BLE001
        pass

