"""
compilation.py
--------------
Sammelvideos: mehrere fertige Lieder hintereinander in einem langen Video
("Nursery Rhymes Compilation"). Bei großen Kinderkanälen sind das oft die
stärksten Videos, weil Kinder lange am Stück zuschauen.

Ablauf:
  1. Nach jedem neuen Lied legt run_pipeline.py das fertige Video und das
     Thumbnail im GitHub-Release "song-library" ab. Dieses Release bleibt
     dauerhaft (nicht löschen).
  2. Am eingestellten Wochentag (settings.json -> compilation) baut der
     Lieder-Lauf statt eines neuen Liedes ein Sammelvideo aus den neuesten
     veröffentlichten Liedern, die noch in keinem Sammelvideo waren. Das
     kostet keine Musik- oder Bild-Guthaben, nur einen Upload-Platz.
  3. Kapitel in der Beschreibung (ein Kapitel pro Lied), eigenes Thumbnail
     aus vier Lied-Thumbnails.

Einstellungen (config/settings.json -> compilation):
  enabled    true/false
  weekday    0 = Montag ... 6 = Sonntag (UTC)
  songs      Lieder pro Sammelvideo (Standard 8, etwa 15-18 Minuten)
  min_songs  Mindestens so viele neue Lieder, sonst kein Sammelvideo
  specials   Einmalige Sammelvideos mit fester Liederliste (Liste, optional):
             date       Tag (UTC, JJJJ-MM-TT), an dem es hochgeladen wird
             key        eindeutiger Name, steht danach in published.json
             title      eigener YouTube-Titel
             songs      Song-IDs in genau dieser Reihenfolge (alle muessen
                        im Archiv liegen, sonst kein Video, nur ein Hinweis)
             thumbnail  eigenes Thumbnail (Pfad im Repo, Pflicht: fehlt die
                        Datei, kein Video, nur ein Hinweis)
             min_sec    Mindestlaenge in Sekunden (Standard 29 Minuten,
                        kuerzer: kein Video, nur ein Hinweis)
             intro, hashtags, tags  eigene Beschreibung/Tags (optional);
                        Song-Tags "little bear" und fremde Marken fallen weg
             Specials zaehlen beim Upload-Limit mit, aendern aber weder die
             6-Tage-Regel noch die Liederauswahl der normalen Sammelvideos.
"""

import json
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from PIL import Image, ImageDraw

from . import make_uploader as mu
from . import songs as songlib
from . import weekly
from .brand_assets import avatar, font, hex_rgb

LIB_TAG = "song-library"

# Specials: Mindestlaenge (Sekunden, je Special mit "min_sec" aenderbar) und
# Woerter, bei denen Song-Tags nicht uebernommen werden (fremde Marken)
SPECIAL_MIN_SEC = 29 * 60
BLOCKED_TAG_WORDS = ("cocomelon", "wiggles", "bebefinn", "ms rachel",
                     "super simple songs", "pinkfong", "little baby bum")


# --------------------------------------------------------------------------
# Archiv der fertigen Lied-Videos (GitHub-Release)
# --------------------------------------------------------------------------

def _library(create: bool = False) -> dict | None:
    url = f"{mu.API}/repos/{mu._repo()}/releases/tags/{LIB_TAG}"
    resp = requests.get(url, headers=mu._gh_headers(), timeout=60)
    if resp.status_code == 200:
        return resp.json()
    if resp.status_code != 404:
        resp.raise_for_status()
    if not create:
        return None
    resp = requests.post(f"{mu.API}/repos/{mu._repo()}/releases",
                         headers=mu._gh_headers(), timeout=60,
                         json={"tag_name": LIB_TAG,
                               "name": "Lieder-Archiv (nicht löschen)",
                               "body": "Fertige Lied-Videos und Thumbnails "
                                       "für die Sammelvideos. Bitte nicht "
                                       "löschen.",
                               "prerelease": True})
    resp.raise_for_status()
    return resp.json()


def add_to_library(song_id: str, video: Path, thumbnail: Path) -> None:
    """Legt Video und Thumbnail eines fertigen Liedes im Archiv ab."""
    rel = _library(create=True)
    have = {a["name"] for a in rel.get("assets", [])}
    for path, ctype, ext in ((Path(video), "video/mp4", ".mp4"),
                             (Path(thumbnail), "image/jpeg", ".jpg")):
        name = f"{song_id}{ext}"
        if name in have or not path.exists():
            continue
        if path.name != name:
            target = path.with_name(name)
            target.write_bytes(path.read_bytes())
            path = target
        mu.attach_files(rel, [(path, ctype)])
    print(f"  Im Lieder-Archiv abgelegt: {song_id}")


def library_ids(rel: dict | None) -> set[str]:
    names = {a["name"] for a in (rel or {}).get("assets", [])}
    return {n[:-4] for n in names
            if n.endswith(".mp4") and f"{n[:-4]}.jpg" in names}


# --------------------------------------------------------------------------
# Auswahl und Fälligkeit
# --------------------------------------------------------------------------

def _cfg(settings: dict) -> dict:
    return settings.get("compilation") or {}


def special_due(settings: dict, state: dict,
                now: datetime | None = None) -> dict | None:
    """Einmaliges Sammelvideo (compilation.specials), das heute (UTC) dran
    ist und noch nicht hochgeladen wurde. Sonst None."""
    cfg = _cfg(settings)
    if not cfg.get("enabled"):
        return None
    now = now or datetime.now(timezone.utc)
    done = {c.get("key") for c in state.get("compilations", [])
            if c.get("special")}
    for sp in cfg.get("specials") or []:
        if sp.get("date") == now.date().isoformat() \
                and sp.get("key") and sp["key"] not in done:
            return sp
    return None


def special_songs(special: dict, catalog: list[dict],
                  available: set[str]) -> tuple[list[dict], list[str]]:
    """Lieder eines Specials in fester Reihenfolge und die Song-IDs, die
    fehlen (nicht im Archiv oder nicht in songs/)."""
    by_id = {s["id"]: s for s in catalog}
    ids = special.get("songs") or []
    missing = [sid for sid in ids if sid not in available or sid not in by_id]
    return [by_id[sid] for sid in ids if sid in by_id], missing


# --------------------------------------------------------------------------
# Video, Thumbnail, Texte
# --------------------------------------------------------------------------

def _duration(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                          "format=duration", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True, check=True)
    return float(out.stdout.strip())


def _mmss(t: float) -> str:
    t = int(t)
    return f"{t // 60}:{t % 60:02d}"


def _short(title: str) -> str:
    for p in ("Humbi’s ", "Humbi's ", "Little Bear’s ", "Little Bear's "):
        if title.startswith(p):
            return title[len(p):]
    return title


def _ffmpeg(cmd: list[str]) -> None:
    """ffmpeg starten; bei einem Fehler steht die Meldung im Lauf-Protokoll
    (frueher fehlte sie: 'exit status 251' ohne Grund)."""
    r = subprocess.run(cmd, capture_output=True, text=True,
                       errors="ignore")
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg Fehler {r.returncode}: "
                           f"{(r.stderr or '').strip()[-900:]}")


def concat_list(parts: list[Path], lst: Path) -> Path:
    lst.write_text("".join(f"file '{Path(p).resolve().as_posix()}'\n"
                           for p in parts), encoding="utf-8")
    return lst


def encode_for_make(src: Path, out: Path, settings: dict,
                    cfg: dict | None = None) -> Path:
    """Kodiert ein langes Video so, dass es unter max_file_mb bleibt (Make
    Core nimmt hoechstens 100 MB pro Datei).

    Frueher: Zwei-Durchgang-Kodierung (-pass 1/2). Die brach auf GitHub seit
    dem 25.10. mit 'exit status 251' ab, darum gab es keine Sammelvideos
    mehr. Jetzt ein Durchgang mit fester Qualitaet (CRF) und Bitraten-Deckel
    (maxrate/bufsize): Flache Kinderbuch-Bilder sehen damit auch bei rund
    250 kbit/s sauber aus. Ist die Datei trotzdem zu gross, wird der Deckel
    gesenkt und neu kodiert."""
    cfg = cfg or {}
    v = settings.get("video", {})
    max_mb = float(cfg.get("max_file_mb", v.get("max_file_mb", 92)))
    audio_k = int(cfg.get("audio_kbps", 112))
    crf = str(cfg.get("crf", 23))
    duration = _duration(src)
    budget_k = max_mb * 8 * 1024 * 0.93 / duration       # kbit/s gesamt
    video_k = int(min(int(cfg.get("max_video_kbps", 900)),
                      budget_k - audio_k))
    for _ in range(4):
        if video_k < 90:
            raise RuntimeError(f"Video zu lang fuer {max_mb:.0f} MB "
                               f"({_mmss(duration)}).")
        print(f"  Kodiere {_mmss(duration)} mit hoechstens {video_k} kbit/s "
              f"Bild + {audio_k} kbit/s Ton...")
        _ffmpeg(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src),
                 "-c:v", "libx264", "-preset", str(cfg.get("preset", "medium")),
                 "-tune", str(cfg.get("tune", "animation")), "-crf", crf,
                 "-maxrate", f"{video_k}k", "-bufsize", f"{video_k * 2}k",
                 "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", f"{audio_k}k",
                 "-movflags", "+faststart", str(out)])
        mb = out.stat().st_size / 1024 / 1024
        if mb <= max_mb:
            print(f"  Datei: {mb:.0f} MB (Grenze {max_mb:.0f} MB)")
            return out
        video_k = int(video_k * max_mb / mb * 0.9)
    raise RuntimeError(f"Datei bleibt ueber {max_mb:.0f} MB.")


def join_videos(parts: list[Path], out: Path, settings: dict,
                cfg: dict | None = None) -> Path:
    """Hängt die Lied-Videos aneinander (gleiche Pipeline, gleiche Codecs:
    ohne Neukodierung) und kodiert das Ergebnis passend fuer Make."""
    lst = concat_list(parts, out.with_suffix(".txt"))
    joined = out.with_name(out.stem + "_joined.mp4")
    _ffmpeg(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat",
             "-safe", "0", "-i", str(lst), "-c", "copy", str(joined)])
    max_mb = float((cfg or {}).get(
        "max_file_mb", settings.get("video", {}).get("max_file_mb", 92)))
    if joined.stat().st_size / 1024 / 1024 > max_mb:
        encode_for_make(joined, out, settings, cfg)
        joined.unlink(missing_ok=True)
    else:
        joined.replace(out)
    lst.unlink(missing_ok=True)
    return out


def make_thumbnail(thumbs: list[Path], minutes: int, settings: dict,
                   out: Path) -> Path:
    """Vier Lied-Thumbnails als Raster, in der Mitte ein Schild mit der
    Laufzeit."""
    w, h = 1280, 720
    colors = settings["brand"]["colors"]
    img = Image.new("RGB", (w, h), hex_rgb(colors["yellow"]))
    tiles = (thumbs * 4)[:4]
    gap = 8
    tw, th = (w - 3 * gap) // 2, (h - 3 * gap) // 2
    for i, p in enumerate(tiles):
        t = Image.open(p).convert("RGB").resize((tw, th), Image.LANCZOS)
        img.paste(t, (gap + (i % 2) * (tw + gap), gap + (i // 2) * (th + gap)))
    img = img.convert("RGBA")
    draw = ImageDraw.Draw(img)
    label = f"{minutes} MIN"
    sub = "SING-ALONG MIX"
    f1, f2 = font(settings, 120), font(settings, 54)
    bw = int(max(draw.textlength(label, font=f1),
                 draw.textlength(sub, font=f2)) + 120)
    bh = 250
    x0, y0 = (w - bw) // 2, (h - bh) // 2
    draw.rounded_rectangle((x0, y0, x0 + bw, y0 + bh), radius=48,
                           fill=hex_rgb(colors["yellow"]) + (245,),
                           outline=hex_rgb(colors["dark_brown"]), width=8)
    for text, fnt, y in ((label, f1, y0 + 18), (sub, f2, y0 + 160)):
        tx = (w - draw.textlength(text, font=fnt)) / 2
        draw.text((tx, y), text, font=fnt, fill=(255, 255, 255),
                  stroke_width=8, stroke_fill=hex_rgb(colors["dark_brown"]))
    try:
        av = avatar(settings, 190, ring=8)
        img.alpha_composite(av, (w - 190 - 24, h - 190 - 20))
    except Exception:  # noqa: BLE001
        pass
    out.parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGB").save(out, "JPEG", quality=90, optimize=True)
    return out


def build_meta(songs: list[dict], durations: list[float],
               settings: dict, special: dict | None = None) -> dict:
    from .metadata import title_emoji
    special = special or {}
    channel = settings["brand"]["channel_name"]
    total = sum(durations)
    minutes = max(1, round(total / 60))
    emojis = "".join(list(dict.fromkeys(title_emoji(s) for s in songs))[:3])
    names = [_short(s["title"]) for s in songs]
    title = (f"{minutes} Min Nursery Rhymes for Toddlers {emojis} | "
             f"{names[0]}, {names[1]} & More | {channel}")
    if len(title) > 100:
        title = (f"{minutes} Min Nursery Rhymes for Toddlers {emojis} | "
                 f"{names[0]} & More")
    if len(title) > 100:
        title = f"{minutes} Min Nursery Rhymes for Toddlers | {channel}"
    if special.get("title"):
        title = special["title"].strip()[:100]

    t, chapters = 0.0, []
    for s, d in zip(songs, durations):
        chapters.append(f"{_mmss(t)} {s['title']}")
        t += d
    parts = [
        special.get("intro") or
        f"{minutes} minutes of sing-along songs with Humbi! "
        f"{len(songs)} gentle, easy-to-follow songs for toddlers and "
        "preschoolers, with on-screen lyrics so little ones can sing along.",
        "Songs in this video:\n" + "\n".join(chapters),
        f"Parents: subscribe to {channel} for new sing-along songs every "
        + ("day and new stories every week." if special else
           "day and a new story every week."),
        "Pictures and music were created with the help of AI tools and put "
        f"together by the {channel} team.",
        special.get("hashtags") or "#nurseryrhymes #kidssongs #singalong",
    ]
    description = "\n\n".join(parts).replace("<", "").replace(">", "")[:4900]

    base = list(special.get("tags") or []) + [
            "nursery rhymes compilation", "kids songs compilation",
            "toddler songs", "nursery rhymes", "kids songs",
            "songs for kids", "sing along", "humbi bear", "tiny tune bear"]
    song_tags = [x for s in songs for x in s.get("tags", [])]
    if special:
        song_tags = [x for x in song_tags if not _blocked_tag(x)]
    tags, n = [], 0
    for tag in base + song_tags:
        tag = tag.strip()
        if not tag or tag in tags or n + len(tag) + 2 > 480:
            continue
        tags.append(tag)
        n += len(tag) + 2

    up = settings["upload"]
    return {"title": title, "description": description, "tags": tags,
            "category_id": up["category_id"],
            "made_for_kids": up["made_for_kids"],
            "contains_synthetic_media": up["contains_synthetic_media"],
            "privacy_status": up["privacy_status"],
            "default_language": "en"}


def _blocked_tag(tag: str) -> bool:
    """Song-Tags, die ein Special nicht uebernimmt: "little bear" allein
    und fremde Kanaele/Marken."""
    low = tag.strip().lower()
    return low == "little bear" or any(b in low for b in BLOCKED_TAG_WORDS)


def _special_thumbnail(special: dict) -> Path | None:
    """Eigenes Thumbnail eines Specials (Pflicht). None, wenn es fehlt."""
    if not special.get("thumbnail"):
        return None
    from .config import resolve
    p = resolve(special["thumbnail"])
    return p if p.exists() else None


def _special_problem(special: dict, problems: list[str]) -> None:
    """Fehlt etwas, gibt es kein Video, nur einen Hinweis."""
    text = "; ".join(problems)
    print(f"Sammelvideo '{special['key']}': {text}. Kein Video.")
    try:
        from . import telegram_sender as tg
        if tg.enabled():
            tg.send_message(f"<b>Sonder-Sammelvideo nicht gebaut:</b> "
                            f"{tg.esc(special['key'])}\n{tg.esc(text)}\n"
                            "Sag Claude Bescheid.")
    except Exception:  # noqa: BLE001
        pass


# --------------------------------------------------------------------------
# Ablauf
# --------------------------------------------------------------------------

def run_if_due(settings: dict, state: dict, catalog: list[dict],
               out_dir: Path, upload: bool = True) -> bool:
    """Einmaliges Sonder-Sammelvideo (compilation.specials), wenn heute dran.
    Die woechentlichen Sammelvideos laufen ueber run_weekly() (Samstag).
    Gibt True zurueck, wenn eines hochgeladen wurde."""
    special = special_due(settings, state)
    if not special:
        return False
    rel = _library()
    picked, missing = special_songs(special, catalog, library_ids(rel))
    thumb = _special_thumbnail(special)
    problems = []
    if missing or not picked:
        problems.append("fehlt im Lieder-Archiv: "
                        + (", ".join(missing) or "(keine Lieder)"))
    if thumb is None:
        problems.append("Thumbnail fehlt: "
                        f"{special.get('thumbnail') or '(nicht eingetragen)'}")
    dup = weekly.duplicate_problem("special", [s["id"] for s in picked],
                                   state, settings)
    if dup:
        problems.append(f"doppelt: {dup}")
    if problems:
        _special_problem(special, problems)
        return False
    print(f"\n=== Sonder-Sammelvideo aus {len(picked)} Liedern ===")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d") + f"-{special['key']}"
    work = out_dir / f"compilation-{stamp}"
    work.mkdir(parents=True, exist_ok=True)
    videos = [mu.download_asset(rel, f"{s['id']}.mp4", work / f"{s['id']}.mp4")
              for s in picked]
    durations = [_duration(v) for v in videos]
    need_sec = float(special.get("min_sec", SPECIAL_MIN_SEC))
    if sum(durations) < need_sec:
        _special_problem(special, [f"zu kurz: {_mmss(sum(durations))} "
                                   f"(mindestens {_mmss(need_sec)})"])
        return False
    video = join_videos(videos, work / f"compilation-{stamp}.mp4", settings,
                        _cfg(settings))
    meta = build_meta(picked, durations, settings, special)
    if not upload:
        print(f"  Kein Upload. Ergebnis: {video}")
        return False
    return upload_long("compilation", video, thumb, meta,
                       [s["id"] for s in picked], state,
                       {"special": True, "key": special["key"]},
                       f"compilation-{stamp}")


def upload_long(kind: str, video: Path, thumb: Path, meta: dict,
                songs: list[str], state: dict, extra: dict,
                upload_id: str) -> bool:
    """Langes Video ueber Make hochladen und sofort protokollieren.
    Antwortet Make nicht rechtzeitig (Timeout), ist das Video vielleicht
    schon oben: dann als 'uncertain' eintragen, damit es NICHT noch einmal
    hochgeladen wird (Owner-Regel), und per Telegram Bescheid geben."""
    from . import telegram_sender as tg
    name = "Schlaflied-Video" if kind == "lullaby" else "Sammelvideo"
    base = {"title": meta["title"], "songs": songs, **extra}
    try:
        vid = mu.upload_via_make(video, thumb, meta, upload_id)
    except requests.Timeout:
        weekly.record(state, kind, {**base, "video_id": None,
                                    "status": "uncertain"})
        songlib.save_state(state)
        msg = (f"{name} an Make uebergeben, aber keine Antwort: "
               f"{meta['title']}. Bitte im YouTube Studio nachsehen. Es wird "
               "nicht erneut hochgeladen.")
        print("  " + msg)
        if tg.enabled():
            try:
                tg.send_message(tg.esc(msg))
            except Exception:  # noqa: BLE001
                pass
        return True
    weekly.record(state, kind, {**base, "video_id": vid,
                                "status": "uploaded"})
    songlib.save_state(state)
    if tg.enabled():
        try:
            tg.send_message(f"<b>Neues {name} online:</b> "
                            f"{tg.esc(meta['title'])}"
                            + (f"\nhttps://youtu.be/{vid}" if vid else ""))
        except Exception:  # noqa: BLE001
            pass
    return True


# --------------------------------------------------------------------------
# Probe (nur bauen, kein Upload)
# --------------------------------------------------------------------------

PROBE_PREFIX = "compilation-probe:"


def probe_key(song_arg: str | None) -> str | None:
    """Special-Key aus "--song compilation-probe:<key>", sonst None."""
    arg = (song_arg or "").strip()
    if not arg.lower().startswith(PROBE_PREFIX):
        return None
    return arg[len(PROBE_PREFIX):].strip() or None


def probe(settings: dict, catalog: list[dict], out_dir: Path,
          key: str) -> int:
    """Baut das Special <key> sofort (Datum egal) zur Kontrolle: kein Upload,
    kein Eintrag in published.json, kein Upload-Platz, keine Telegram-
    Meldung. Fehlt etwas, wird mit dem Rest gebaut und alles in probe.txt
    notiert (fehlendes Thumbnail: Raster wie sonntags). Ergebnis in
    out_dir/compilation-probe-<key>/ (der Workflow sichert
    assets/output/*/*.mp4, *.jpg und youtube.json 2 Tage als Artifact).
    Gibt 0 zurueck, wenn ein Video gebaut wurde, sonst 1."""
    specials = {sp.get("key"): sp
                for sp in _cfg(settings).get("specials") or []}
    special = specials.get(key)
    if not special:
        print(f"Probe: Special '{key}' steht nicht in config/settings.json "
              f"(vorhanden: {', '.join(k for k in specials if k) or '-'}).")
        return 1
    print(f"\n=== Probe Sammelvideo '{key}' (kein Upload) ===")
    rel = _library()
    picked, missing = special_songs(special, catalog, library_ids(rel))
    problems = []
    if missing:
        problems.append("fehlt im Lieder-Archiv: " + ", ".join(missing))
    have = library_ids(rel)
    picked = [s for s in picked if s["id"] in have]
    if not picked:
        print("Probe: kein Lied des Specials liegt im Archiv. Kein Video.")
        return 1
    thumb = _special_thumbnail(special)
    if thumb is None:
        problems.append("Thumbnail fehlt: "
                        f"{special.get('thumbnail') or '(nicht eingetragen)'}"
                        " (Probe nutzt das Raster)")
    work = out_dir / f"compilation-probe-{key}"
    work.mkdir(parents=True, exist_ok=True)
    videos, thumbs = [], []
    for s in picked:
        videos.append(mu.download_asset(rel, f"{s['id']}.mp4",
                                        work / f"{s['id']}.mp4"))
        thumbs.append(mu.download_asset(rel, f"{s['id']}.jpg",
                                        work / f"{s['id']}.jpg"))
    durations = [_duration(v) for v in videos]
    need_sec = float(special.get("min_sec", SPECIAL_MIN_SEC))
    if sum(durations) < need_sec:
        problems.append(f"zu kurz: {_mmss(sum(durations))} (mindestens "
                        f"{_mmss(need_sec)})")
    video = join_videos(videos, work / f"compilation-probe-{key}.mp4",
                        settings)
    if thumb is None:
        thumb = make_thumbnail(thumbs, max(1, round(sum(durations) / 60)),
                               settings, work / f"compilation-probe-{key}.jpg")
    meta = build_meta(picked, durations, settings, special)
    (work / "youtube.json").write_text(
        json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    # Einzel-Lieder wieder loeschen, damit das Artifact nur das Ergebnis
    # enthaelt (sie liegen weiter im Archiv)
    for p in videos + thumbs:
        if p != video and p != thumb:
            p.unlink(missing_ok=True)
    work.joinpath(f"compilation-probe-{key}.txt").unlink(missing_ok=True)
    mb = video.stat().st_size / 1024 / 1024
    report = [f"Probe {key}: {meta['title']}",
              f"Lieder: {len(picked)} von {len(special.get('songs') or [])}",
              f"Laenge: {_mmss(sum(durations))}, Datei: {mb:.0f} MB",
              f"Thumbnail: {thumb.name}",
              "Probleme: " + ("; ".join(problems) or "keine"),
              "Kein Upload, kein Eintrag in published.json."]
    work.joinpath("probe.txt").write_text("\n".join(report) + "\n",
                                          encoding="utf-8")
    print("  " + "\n  ".join(report))
    return 0


# --------------------------------------------------------------------------
# Woechentliches Themen-Sammelvideo (Samstag, 30-45 Minuten)
# --------------------------------------------------------------------------
#
# Einstellungen: config/settings.json -> compilation
#   themes        Liste {key, name, title, thumb_text, intro, motif,
#                 keywords, months (optional, z. B. [12, 1]), playlist_id}
#   target_min    Ziel-Laenge in Minuten (es wird bis dahin aufgefuellt)
#   min_min / max_min  erlaubte Laenge
#   max_overlap   hoechstens so viel Anteil gleicher Lieder wie ein frueheres
#                 Sammelvideo (siehe src/weekly.py)
#   playlist_id   Playlist fuer alle Sammelvideos (Thema kann eigene haben)

DEFAULT_SONG_SEC = 130.0


def _text(song: dict) -> str:
    return " ".join([song.get("title", ""), song.get("learning_goal", ""),
                     " ".join(song.get("tags", []))]).lower()


def _hits(words: list[str], text: str) -> int:
    import re
    return sum(1 for w in words or []
               if re.search(r"\b" + re.escape(str(w).lower()), text))


def theme_of(song: dict, themes: list[dict]) -> str | None:
    """Thema mit den meisten Treffern (Titel, Lernziel, Tags); bei
    Gleichstand das Thema, das in der Liste weiter oben steht."""
    # Klassiker und Schlaflieder gehoeren immer zu ihrem eigenen Thema
    # (Thema mit "classic": true bzw. "lullaby": true), falls es eins gibt
    if song.get("classic"):
        own = next((t for t in themes if t.get("classic")), None)
        if own:
            return own["key"]
    if str(song.get("category") or "").lower() == "lullaby":
        own = next((t for t in themes if t.get("lullaby")), None)
        if own:
            return own["key"]
    text = _text(song)
    best = max(((_hits(t.get("keywords"), text), -i)
                for i, t in enumerate(themes)), default=(0, 0))
    return themes[-best[1]]["key"] if best[0] > 0 else None


def est_seconds(song: dict, settings: dict, known: dict) -> float:
    if song["id"] in known:
        return float(known[song["id"]])
    try:
        s = songlib.ensure_min_duration(song, settings["min_duration_sec"])
        return max(DEFAULT_SONG_SEC, songlib.total_duration(s))
    except Exception:  # noqa: BLE001
        return DEFAULT_SONG_SEC


DEFAULT_THEME_COOLDOWN_DAYS = 0


def _theme_order(themes: list[dict], state: dict, now: datetime,
                 exclude: set[str] | None = None,
                 cooldown_days: int = DEFAULT_THEME_COOLDOWN_DAYS
                 ) -> list[dict]:
    """Saisonthema (z. B. Winter im Dezember) zuerst, danach das Thema, das
    am laengsten nicht dran war. exclude = Themen, die nicht in Frage kommen
    (Sonntags-Ersatz: Thema vom Samstag derselben Woche).
    Themen duerfen sich jede Woche wiederholen (Owner-Klarstellung
    5.12.2026, compilation.theme_cooldown_days = 0); verhindert wird nur ein
    im Kern gleiches Video (max_overlap, src/weekly.py). Mit
    cooldown_days > 0 waere dasselbe Thema hoechstens alle so viele Tage
    dran, auch das Saisonthema."""
    last = {}
    for c in weekly.history(state, "compilation"):
        if c.get("theme"):
            last[c["theme"]] = max(last.get(c["theme"], ""),
                                   c.get("date", ""))
    blocked = set(exclude or set())
    for key_, ts in last.items():
        if cooldown_days > 0 and ts and (now.date() - weekly._parse(ts).date()).days < cooldown_days:
            blocked.add(key_)

    def key(t: dict):
        seasonal = bool(t.get("months"))
        return (0 if seasonal else 1, last.get(t["key"], ""))
    usable = [t for t in themes
              if (not t.get("months") or now.month in t["months"])
              and t["key"] not in blocked]
    return sorted(usable, key=key)


def plan_compilation(settings: dict, state: dict, catalog: list[dict],
                     available: set[str], now: datetime | None = None,
                     known: dict | None = None,
                     exclude_themes: set[str] | None = None,
                     styles: tuple[str, ...] | None = None) -> dict | None:
    """Thema und Liederliste fuer das naechste Sammelvideo. Lieder, die
    noch in keinem (oder in den wenigsten) langen Videos waren, kommen
    zuerst. None, wenn kein Thema genug Lieder hat oder alles doppelt waere."""
    cfg = _cfg(settings)
    now = now or datetime.now(timezone.utc)
    known = known or {}
    themes = cfg.get("themes") or []
    target = float(cfg.get("target_min", 32)) * 60
    min_sec = float(cfg.get("min_min", 30)) * 60
    max_sec = float(cfg.get("max_min", 45)) * 60
    used = weekly.usage(state)
    focus = settings.get("songwriter", {}).get("focus") or {}
    recency = {e["id"]: i for i, e in enumerate(state.get("published", []))}
    groups = weekly.by_style([s for s in catalog if s["id"] in available],
                             state, settings)
    notes: list[str] = []
    # Neue Lieder (Gemini-Bilder) zuerst; reichen sie fuer kein Thema
    # (30 Minuten), nur alte Lieder (OpenAI-Bilder). Nie gemischt
    # (Owner-Regel 3.12.2026).
    for style in styles or weekly.STYLES:
        plan = _plan_from(groups[style], style, themes, state, now, settings,
                          known, used, focus, recency, target, min_sec,
                          max_sec, notes, exclude_themes)
        if plan:
            plan["image_style"] = style
            return plan
    print("Sammelvideo: kein Thema passt (" + "; ".join(notes) + ").")
    return None


def _plan_from(songs, style, themes, state, now, settings, known, used,
               focus, recency, target, min_sec, max_sec, notes,
               exclude_themes=None):
    """Themenplan nur aus den Liedern eines Bildstils (siehe
    plan_compilation)."""
    def ranked(keys: list[str]) -> list[dict]:
        return sorted([s for s in songs if theme_of(s, themes) in keys],
                      key=lambda s: (used.get(s["id"], 0),
                                     songlib._focus_score(s, focus),
                                     -recency.get(s["id"], -1)))

    cooldown = int(settings.get("compilation", {}).get(
        "theme_cooldown_days", DEFAULT_THEME_COOLDOWN_DAYS))
    for theme in _theme_order(themes, state, now, exclude_themes, cooldown):
        pool = ranked([theme["key"]])
        core = {s["id"] for s in pool}
        # Saisonthema mit wenigen eigenen Liedern (z. B. Winter): ab
        # min_core_songs mit passenden Liedern anderer Themen auffuellen
        # (eigene Lieder bleiben vorn), sonst Thema auslassen
        if theme.get("fill_from"):
            need = int(theme.get("min_core_songs", 5))
            if len(pool) < need:
                notes.append(f"{style}/{theme['key']}: nur {len(pool)} "
                             "eigene Lieder "
                             f"(mindestens {need})")
                continue
            pool = pool + ranked(theme["fill_from"])
        picked, total = [], 0.0
        for s in pool:
            d = est_seconds(s, settings, known)
            if total + d > max_sec:
                continue
            picked.append(s)
            total += d
            if total >= target:
                break
        if total < min_sec:
            notes.append(f"{style}/{theme['key']}: nur {_mmss(total)} Lieder")
            continue
        # starke Themen (Statistik) an den Anfang, Rest wie gewaehlt
        order = {s["id"]: i for i, s in enumerate(picked)}
        picked.sort(key=lambda s: (s["id"] not in core,
                                   songlib._focus_score(s, focus),
                                   order[s["id"]]))
        dup = weekly.duplicate_problem("compilation",
                                       [s["id"] for s in picked], state,
                                       settings)
        if dup:
            notes.append(f"{style}/{theme['key']}: {dup}")
            continue
        return {"theme": theme, "songs": picked, "est_sec": total,
                "pool": pool, "notes": notes}
    return None


def _volume(theme: dict, state: dict) -> int:
    return 1 + sum(1 for c in weekly.history(state, "compilation")
                   if c.get("theme") == theme["key"])


def theme_meta(theme: dict, songs: list[dict], durations: list[float],
               settings: dict, state: dict) -> dict:
    """Titel ohne Stichwort-Stapel: Thema + Humbi Bear + Laenge."""
    channel = settings["brand"]["channel_name"]
    cfg = _cfg(settings)
    minutes = max(1, round(sum(durations) / 60))
    vol = _volume(theme, state)
    name = theme.get("title") or f"{theme['name']} with {channel}"
    # Suchbarer Titel (Owner-Freigabe 28.12.2026): Thema zuerst, dann
    # Laenge und Suchbegriff, Kanal am Ende
    title = (name + (f" Vol. {vol}" if vol > 1 else "")
             + f" | {minutes} Min Nursery Rhymes & Kids Songs | {channel}")
    if len(title) > 100:
        title = (name + (f" Vol. {vol}" if vol > 1 else "")
                 + f" | {minutes} Minutes | {channel}")
    t, chapters = 0.0, []
    for s, d in zip(songs, durations):
        chapters.append(f"{_mmss(t)} {s['title']}")
        t += d
    parts = [
        (theme.get("intro") or "").replace("{minutes}", str(minutes))
        or f"{minutes} minutes of sing-along songs with Humbi!",
        "Songs in this video:\n" + "\n".join(chapters),
        f"New nursery rhymes from {channel} every week and a sing-along mix "
        "every Saturday.",
        "Songs, pictures and music were created with the help of AI tools "
        f"and checked and put together by the {channel} team.",
        theme.get("hashtags") or "#kidssongs #singalong #humbibear",
    ]
    description = "\n\n".join(parts).replace("<", "").replace(">", "")[:4900]
    tags, n = [], 0
    for tag in list(theme.get("tags") or []) + [
            "kids songs", "songs for toddlers", "sing along", "humbi bear"]:
        tag = tag.strip()
        if tag and tag not in tags and n + len(tag) + 2 <= 400:
            tags.append(tag)
            n += len(tag) + 2
    up = settings["upload"]
    meta = {"title": title[:100], "description": description, "tags": tags,
            "category_id": up["category_id"],
            "made_for_kids": up["made_for_kids"],
            "contains_synthetic_media": up["contains_synthetic_media"],
            "privacy_status": up["privacy_status"],
            "default_language": "en"}
    pl = theme.get("playlist_id") or cfg.get("playlist_id")
    if pl:
        meta["playlist_id"] = pl
    return meta


def gemini_scene(prompt: str, settings: dict, out: Path,
                 friends: list[str] | None = None) -> Path:
    """Ein Gemini-Bild mit Humbi-Vorlage (und hoechstens einem Freund)."""
    from . import gemini_image
    from .image_generator import _gemini_dir
    if out.exists():
        return out
    d = _gemini_dir(settings)
    refs = [d / "humbi_full.png"]
    for f in friends or []:
        if (d / f"{f}_full.png").exists():
            refs.append(d / f"{f}_full.png")
    raw = gemini_image.generate(prompt, [r for r in refs if r.exists()],
                                settings["images"].get("model"), "16:9")
    out.parent.mkdir(parents=True, exist_ok=True)
    import io
    Image.open(io.BytesIO(raw)).convert("RGB").save(out, "PNG")
    return out


def theme_thumbnail_prompt(theme: dict) -> str:
    from .image_generator import GEMINI_MASCOT, GEMINI_STYLE
    return (
        "Create an image. A YouTube thumbnail illustration for a long "
        f"toddler sing-along video: {theme['name']}. "
        "Close-up: the little bear cub with headphones from the first "
        "attached reference image, big in the frame (head and upper body), "
        "facing the viewer with a clear, happy, natural smile. "
        f"Motif: {theme.get('motif', theme['name'])} "
        "Composition: the characters stand in the right 60 percent of the "
        "picture with large, fully visible faces. The left 40 percent, "
        "especially the upper-left area, is a calm, simple, softly "
        "out-of-focus part of the same background with no characters and "
        "no important objects. Exactly one bear cub. Every head completely "
        "inside the picture. Gentle, friendly expressions: no shocked or "
        "screaming faces, nothing sensational. Keep the bear cub exactly "
        f"like the reference ({GEMINI_MASCOT}). Style: {GEMINI_STYLE}, "
        "bright colours and good contrast. Wide 16:9, illustration fills the "
        "whole frame, no border. Child-friendly and safe. Absolutely no "
        "text anywhere: no title, no words, no letters, no numbers, no logos.")


def long_thumbnail(base: Path | None, text: str, settings: dict, out: Path,
                   fallback_thumbs: list[Path] | None = None,
                   minutes: int = 0) -> Path:
    """Titel in die freie Ecke (neuer Thumbnail-Code). Ohne Bild: Raster
    aus Lied-Thumbnails wie frueher."""
    from .thumbnail_generator import render_thumbnail
    if base is not None:
        try:
            return render_thumbnail(base, text, settings, out)
        except Exception as e:  # noqa: BLE001
            print(f"  Thumbnail-Overlay fehlgeschlagen ({e}), nehme Raster.")
    return make_thumbnail(fallback_thumbs or [], minutes, settings, out)


def build_weekly(settings: dict, state: dict, catalog: list[dict],
                 out_dir: Path, tag: str = "",
                 exclude_themes: set[str] | None = None,
                 styles: tuple[str, ...] | None = None) -> dict | None:
    """Baut das Themen-Sammelvideo (ohne Upload). Rueckgabe {video, thumb,
    meta, songs, theme, work} oder None. exclude_themes: diese Themen nicht
    nehmen (Sonntags-Ersatz: Thema vom Samstag)."""
    cfg = _cfg(settings)
    rel = _library()
    have = library_ids(rel)
    plan = plan_compilation(settings, state, catalog, have,
                            exclude_themes=exclude_themes, styles=styles)
    if not plan:
        return None
    theme = plan["theme"]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    work = out_dir / f"compilation-{stamp}-{theme['key']}{tag}"
    work.mkdir(parents=True, exist_ok=True)
    print(f"\n=== Sammelvideo '{theme['name']}' (Bildstil "
          f"{plan['image_style']}) aus {len(plan['songs'])} "
          f"Liedern (geschaetzt {_mmss(plan['est_sec'])}) ===")
    picked, videos, durations = [], [], []
    min_sec = float(cfg.get("min_min", 30)) * 60
    max_sec = float(cfg.get("max_min", 45)) * 60
    queue = list(plan["songs"]) + [s for s in plan["pool"]
                                   if s not in plan["songs"]]
    for s in queue:
        if s not in plan["songs"] and sum(durations) >= min_sec:
            break
        v = mu.download_asset(rel, f"{s['id']}.mp4", work / f"{s['id']}.mp4")
        d = _duration(v)
        if sum(durations) + d > max_sec:
            v.unlink(missing_ok=True)
            continue
        picked.append(s)
        videos.append(v)
        durations.append(d)
    total = sum(durations)
    if total < min_sec:
        print(f"Sammelvideo: nur {_mmss(total)} (mindestens {_mmss(min_sec)}).")
        return None
    dup = weekly.duplicate_problem("compilation", [s["id"] for s in picked],
                                   state, settings)
    if dup:
        print(f"Sammelvideo: {dup}.")
        return None
    video = join_videos(videos, work / f"compilation-{theme['key']}.mp4",
                        settings, cfg)
    minutes = max(1, round(total / 60))
    meta = theme_meta(theme, picked, durations, settings, state)
    base = None
    try:
        base = gemini_scene(theme_thumbnail_prompt(theme), settings,
                            work / "thumb_base.png", theme.get("friends"))
    except Exception as e:  # noqa: BLE001
        print(f"  Thumbnail-Bild fehlgeschlagen ({str(e)[:200]}).")
    fallback = []
    if base is None:
        fallback = [mu.download_asset(rel, f"{s['id']}.jpg",
                                      work / f"{s['id']}.jpg")
                    for s in picked[:4]]
    thumb = long_thumbnail(base, theme.get("thumb_text") or theme["name"],
                           settings, work / f"compilation-{theme['key']}.jpg",
                           fallback, minutes)
    (work / "youtube.json").write_text(
        json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    for v in videos:
        v.unlink(missing_ok=True)
    print(f"  {meta['title']} ({_mmss(total)}, "
          f"{video.stat().st_size / 1024 / 1024:.0f} MB)")
    return {"video": video, "thumb": thumb, "meta": meta, "work": work,
            "songs": [s["id"] for s in picked], "theme": theme["key"],
            "image_style": plan["image_style"],
            "durations": durations}


def run_weekly(settings: dict, state: dict, catalog: list[dict],
               out_dir: Path) -> bool:
    """Samstags-Sammelvideo bauen und hochladen. True = hochgeladen."""
    try:
        res = build_weekly(settings, state, catalog, out_dir)
    except Exception as e:  # noqa: BLE001
        weekly.log_attempt(state, "compilation", "error", str(e))
        songlib.save_state(state)
        raise
    if not res:
        weekly.log_attempt(state, "compilation", "skipped",
                           "kein passendes Thema / zu wenige Lieder")
        songlib.save_state(state)
        return False
    weekly.log_attempt(state, "compilation", "built", res["meta"]["title"])
    return upload_long("compilation", res["video"], res["thumb"], res["meta"],
                       res["songs"], state,
                       {"theme": res["theme"],
                        "image_style": res["image_style"]},
                       f"compilation-{res['theme']}")


# --------------------------------------------------------------------------
# Sonntags-Ersatz (Owner-Regel 5.12.2026)
# --------------------------------------------------------------------------
#
# Faellt das Schlaflied-Video aus (zu wenige ruhige Lieder pro Bildstil),
# kommt am Sonntag ein zweites Sammelvideo: 30-45 Minuten, eigenes Gemini-
# Thumbnail, Titel wie samstags (ohne Stichwort-Stapel), Playlist der
# Sammelvideos. Alte (OpenAI) und neue (Gemini) Lieder nie gemischt, Thema
# anders als das Sammelvideo derselben Woche, Doppelt-Schutz wie immer
# (hoechstens max_overlap gleiche Lieder zu JEDEM frueheren Sammelvideo,
# also auch zum Samstag). Einstellung: lullaby.fallback_compilation.
#
# Owner-Zusatz 5.12.2026: alte Lieder (OpenAI-Stil) nur bis einschliesslich
# compilation.sunday_old_until (Standard 2026-12-13, also 6.12. und 13.12.).
# Danach nur neue Gemini-Lieder; reichen sie nicht fuer min_min Minuten ohne
# Doppelung, faellt der Sonntag aus (keine alten Lieder als Ersatz).

DEFAULT_SUNDAY_OLD_UNTIL = "2026-12-13"


def sunday_styles(settings: dict, now: datetime) -> tuple[str, ...]:
    """Erlaubte Bildstile fuer das Sonntags-Sammelvideo an diesem Tag."""
    until = str(_cfg(settings).get("sunday_old_until",
                                   DEFAULT_SUNDAY_OLD_UNTIL) or "")
    if until and now.date().isoformat() <= until:
        return weekly.STYLES            # neue zuerst, sonst alte
    return ("gemini",)

def build_sunday(settings: dict, state: dict, catalog: list[dict],
                 out_dir: Path, tag: str = "",
                 now: datetime | None = None) -> dict | None:
    """Baut das Sonntags-Ersatz-Sammelvideo (ohne Upload)."""
    now = now or datetime.now(timezone.utc)
    taken = weekly.themes_this_week(state, now)
    if taken:
        print("Sonntags-Sammelvideo: nicht diese Themen (schon diese Woche): "
              + ", ".join(sorted(taken)))
    styles = sunday_styles(settings, now)
    if styles == ("gemini",):
        print("Sonntags-Sammelvideo: nur neue Lieder (Gemini-Stil), alte "
              "nur bis compilation.sunday_old_until.")
    return build_weekly(settings, state, catalog, out_dir,
                        tag=f"-sonntag{tag}", exclude_themes=taken,
                        styles=styles)


def run_sunday(settings: dict, state: dict, catalog: list[dict],
               out_dir: Path) -> bool:
    """Sonntags-Ersatz-Sammelvideo bauen und hochladen. True = hochgeladen."""
    kind = "sunday_compilation"     # nur fuer das Versuchs-Protokoll
    try:
        res = build_sunday(settings, state, catalog, out_dir)
    except Exception as e:  # noqa: BLE001
        weekly.log_attempt(state, kind, "error", str(e))
        songlib.save_state(state)
        raise
    if not res:
        weekly.log_attempt(state, kind, "skipped",
                           "kein anderes Thema mit genug Liedern / doppelt"
                           " (ab sunday_old_until nur neue Lieder)")
        songlib.save_state(state)
        return False
    weekly.log_attempt(state, kind, "built", res["meta"]["title"])
    return upload_long("compilation", res["video"], res["thumb"], res["meta"],
                       res["songs"], state,
                       {"theme": res["theme"],
                        "image_style": res["image_style"],
                        "replaces": "lullaby"},
                       f"compilation-{res['theme']}-sonntag")
