"""
run_pipeline.py
---------------
Erzeugt die naechsten Tiny-Tune-Bear-Videos und laedt sie ueber Make
auf YouTube hoch. Aus jedem Lied entsteht ausserdem ein Hochformat-Clip
(Strophe + Refrain): als YouTube Short ueber Make und automatisch auf
TikTok (ueber Zernio; ohne ZERNIO_API_KEY per Telegram aufs Handy).

Pro Lied:
  1. Mindestlaenge sicherstellen (Refrain wird bei Bedarf wiederholt)
  2. Gesang mit Melodie erzeugen (ElevenLabs Music) + Wort-Zeitstempel
  3. Szenenbilder mit dem Baeren erzeugen (Gemini mit Figuren-Vorlagen,
     oder fertige Bilder aus assets/prepared/<song-id>)
  4. Karaoke-Untertitel erstellen
  5. Video rendern (Intro, Szenen, Outro, Untertitel, Ton)
  6. Thumbnail (eigenes Gemini-Bild), YouTube-Texte und Short (9:16)
  7. Ueber Make hochladen und in config/published.json eintragen
  8. Short ueber Make hochladen, Clip auf TikTok posten (sonst per Telegram)

Aufrufe:
  python run_pipeline.py                 # naechste(s) Lied(er), mit Upload
  python run_pipeline.py --count 3       # drei Lieder hintereinander
  python run_pipeline.py --song <id>     # ein bestimmtes Lied
  python run_pipeline.py --song auto     # nach Zeitplan: nur wenn ein Video
        # faellig ist (scripts/check_due.py), sonst sofort fertig. So startet
        # der Make-Zeitplan die Lieder (GitHubs eigener Zeitplan ist unzuverlaessig).
  python run_pipeline.py --no-upload     # nur erzeugen, nicht hochladen
  python run_pipeline.py --demo --song <id>
        # kostenloser Probelauf ohne APIs: Platzhalter-Ton und -Bilder,
        # zeigt Aufbau, Karten und Karaoke-Untertitel
  python run_pipeline.py --song weekly-probe:compilation
  python run_pipeline.py --song weekly-probe:lullaby
  python run_pipeline.py --song weekly-probe:sunday
        # Probe des Samstags-Sammelvideos / Sonntags-Schlaflied-Videos /
        # Sonntags-Ersatz-Sammelvideos (anderes Thema als samstags)
        # (src/weekly.py): nur bauen, kein Upload, kein Eintrag
  python run_pipeline.py --song compilation-probe:<special-key>
        # Probe eines Sonder-Sammelvideos (config/settings.json ->
        # compilation.specials): nur bauen, kein Upload, kein Eintrag
"""

import argparse
import json
import subprocess
import sys
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

from PIL import Image, ImageDraw

from src import fast_start
from src import songs as songlib
from src import upload_budget as budget
from src.brand_assets import font, hex_rgb
from src.config import OUTPUT_DIR, load_settings
from src.lyrics_timing import align_windows, line_timings, section_windows
from src.metadata import build_metadata, build_short_metadata, tiktok_caption
from src.secrets_env import load_secrets_env
from src.subtitles import build_ass
from src.thumbnail_generator import short_cover, song_thumbnail, thumb_text
from src.shorts import song_short
from src.video_assembler import render_video


# --------------------------------------------------------------------------
# Demo-Modus (keine Kosten)
# --------------------------------------------------------------------------

def _demo_audio(duration: float, path: Path) -> None:
    notes = [261.6, 293.7, 329.6, 349.2, 392.0, 440.0, 392.0, 329.6]
    beat = 0.5
    # Die Melodie wiederholt sich (mod), damit der Ausdruck kurz bleibt.
    # Neuere ffmpeg-Versionen lehnen sehr lange Ausdruecke ab.
    loop = len(notes) * beat
    expr = "+".join(
        f"0.18*sin(2*PI*{notes[i]}*t)"
        f"*between(mod(t,{loop}),{i * beat},{(i + 1) * beat})"
        f"*exp(-3*(mod(t,{loop})-{i * beat}))"
        for i in range(len(notes)))
    parts = ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
             f"aevalsrc='{expr}':s=44100:d={duration}", "-ac", "2",
             "-b:a", "128k", str(path)]
    subprocess.run(parts, check=True)


def _demo_images(song: dict, settings: dict, out_dir: Path) -> dict:
    colors = settings["brand"]["colors"]
    palette = [colors["mint"], colors["sky"], colors["peach"], colors["yellow"]]
    images = {}
    out_dir.mkdir(parents=True, exist_ok=True)
    for i, s in enumerate(song["sections"]):
        if songlib.is_card(s) or not s.get("lines"):
            continue
        img = Image.new("RGB", (1536, 1024), hex_rgb(palette[i % 4]))
        d = ImageDraw.Draw(img)
        for k in range(6):
            r = 60 + 30 * k
            x, y = 200 + 230 * k, 260 + (k % 2) * 160
            d.ellipse([x - r, y - r, x + r, y + r],
                      fill=hex_rgb(palette[(i + k + 1) % 4]))
        fnt = font(settings, 46)
        d.multiline_text((80, 600), f"[{s['name']}]\n{s['scene'][:120]}",
                         font=fnt, fill=hex_rgb(colors["dark_brown"]))
        p = out_dir / f"scene_{i:02d}_0.png"
        img.save(p)
        images[i] = [p]
    return images


# --------------------------------------------------------------------------
# Ein Lied produzieren
# --------------------------------------------------------------------------

def produce(song: dict, settings: dict, demo: bool) -> dict:
    min_sec = settings["min_duration_sec"]
    # Gesang soll fast sofort beginnen (Zuschauer springen sonst ab)
    song = songlib.shorten_intro(
        song, settings.get("music", {}).get("intro_max_sec", 3))
    # Schneller Anfang (settings.json -> fast_start, nicht fuer Schlaflieder):
    # das Intro faellt weg, das Lied muss auch ohne lang genug sein
    fast = fast_start.active(song, settings)
    song = songlib.ensure_min_duration(
        song, min_sec + (fast_start.intro_seconds(song) if fast else 0))
    work = OUTPUT_DIR / song["id"]
    work.mkdir(parents=True, exist_ok=True)
    print(f"\n=== {song['title']} ({songlib.total_duration(song):.0f} s "
          f"geplant) ===")

    # Bilder zuerst: ist das Bild-Guthaben (Gemini) leer, bricht der Lauf ab,
    # bevor ElevenLabs-Guthaben fuer den Gesang verbraucht wird.
    print("[1/7] Bilder...")
    if demo:
        images = _demo_images(song, settings, work / "images")
    else:
        from src.image_generator import generate_scene_images
        images = generate_scene_images(song, settings, work / "images")

    if fast:
        song, images = fast_start.without_intro(song, images)

    print("[2/7] Gesang...")
    if demo:
        audio_path = work / "song.mp3"
        _demo_audio(songlib.total_duration(song), audio_path)
        from src.music_generator import audio_duration
        music = {"audio_path": audio_path,
                 "duration": audio_duration(audio_path), "words": None}
    else:
        from src.music_generator import generate_song_audio
        music = generate_song_audio(song, settings, work)
        if music["duration"] < min_sec - 0.5:
            print(f"  Zu kurz ({music['duration']:.1f} s), neuer Versuch...")
            (work / "song.mp3").unlink(missing_ok=True)
            (work / "music_meta.json").unlink(missing_ok=True)
            music = generate_song_audio(song, settings, work)
            if music["duration"] < min_sec - 0.5:
                raise songlib.SongError(
                    f"Lied nur {music['duration']:.1f} s lang")

    # Lange Musik-Pausen mitten im Lied kuerzen (src/gaps.py)
    if not demo:
        from src.gaps import close_gaps
        # Der schnelle Start (Gesang sofort) hat Vorrang vor dem Kuerzen
        reserve = (fast_start.trim_point(song, music, settings)
                   if fast else 0.0)
        music = close_gaps(music, settings, work, reserve)

    windows = section_windows(song, music["duration"])
    lines = line_timings(song, windows, music["words"])
    # Bildwechsel und Kapitel an den echten Gesang anpassen
    windows = align_windows(windows, lines)
    opening = None
    if fast:
        cut = fast_start.trim_point(song, music, settings)
        if cut:
            print(f"  Vorlauf gekuerzt: {cut:.1f} s")
            audio = fast_start.trim_audio(music["audio_path"],
                                          work / "song_fast.mp3", cut)
            music = {**music, "audio_path": audio,
                     "duration": music["duration"] - cut}
            windows = fast_start.shift_windows(windows, cut)
            lines = fast_start.shift_lines(lines, cut)
        opening = fast_start.plan_opening(song, settings, windows, images,
                                          lines, work, demo)

    print("[3/7] Karaoke-Untertitel...")
    ass_path = build_ass(lines, settings, work / "subs.ass")

    print("[4/7] Video...")
    video_path = work / f"{song['id']}.mp4"
    render_video(song, settings, music["audio_path"], music["duration"],
                 windows, images, ass_path, video_path, opening,
                 0.0 if fast else 0.4)

    print("[5/7] Thumbnail und Texte...")
    # Eigenes Gemini-Bild (Nahaufnahme, Platz fuer den Titel); faellt es
    # aus, das Szenenbild mit Humbis groesstem Gesicht.
    th = song_thumbnail(song, images, settings, work, demo)
    thumb = th["thumbnail"]
    meta = build_metadata(song, settings, windows)
    (work / "youtube.json").write_text(
        json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")

    short = None
    if settings.get("shorts", {}).get("enabled"):
        print("[6/7] Short / TikTok-Clip (9:16)...")
        try:
            short = song_short(song, settings, music["audio_path"], windows,
                               images, lines, work)
            try:
                # Vorschaubild 9:16 aus dem Thumbnail-Bild statt Standbild
                short["thumbnail"] = short_cover(
                    th["base"], thumb_text(song, settings), settings,
                    work / f"{song['id']}_short.jpg", th["chars"])
            except Exception as e:  # noqa: BLE001
                print(f"  Short-Vorschaubild: Standbild bleibt ({e})")
        except Exception as e:  # noqa: BLE001
            # Ein Fehler beim Clip darf das Hauptvideo nicht verhindern
            traceback.print_exc()
            print(f"  Short uebersprungen: {e}")
    return {"song": song, "video": video_path, "thumbnail": thumb,
            "meta": meta, "short": short}


# --------------------------------------------------------------------------
# Short (YouTube) und TikTok (automatisch ueber Zernio, sonst Telegram)
# --------------------------------------------------------------------------

def send_tiktok_clip(result: dict, settings: dict, video_id: str | None,
                     short_id: str | None, problem: str | None = None) -> None:
    """Clip per Telegram aufs Handy (zum Posten von Hand)."""
    from src import telegram_sender as tg
    song, short = result["song"], result["short"]
    lines = [f"\U0001F3AC <b>Neuer TikTok-Clip:</b> {tg.esc(song['title'])}"]
    if problem:
        lines.append(f"Automatisch posten hat nicht geklappt: "
                     f"{tg.esc(problem[:450])}")
    if video_id:
        lines.append(f"YouTube: https://youtu.be/{video_id}")
    if short_id:
        lines.append(f"Short: https://youtube.com/shorts/{short_id}")
    tg.send_video(short["video"], "\n".join(lines), short["width"],
                  short["height"], short["duration"])
    tg.send_message(
        "Text für TikTok (antippen = kopiert):\n\n"
        f"<code>{tg.esc(tiktok_caption(song, settings))}</code>\n\n"
        "So postest du: Video speichern → TikTok → + → "
        "Video wählen → Text einfügen → unter "
        "„Weitere Optionen“ den Schalter "
        "„KI-generierte Inhalte“ einschalten → Posten.")
    print("  Clip per Telegram geschickt.")


def _mark_tiktok(state: dict, song: dict, info: dict) -> None:
    for entry in reversed(state.get("published", [])):
        if entry["id"] == song["id"]:
            entry["tiktok"] = info
            songlib.save_state(state)
            return


def post_tiktok(result: dict, settings: dict, video_id: str | None,
                short_id: str | None, state: dict) -> bool:
    """Clip automatisch auf TikTok posten (Zernio). True = erledigt
    (dann wird nur noch kurz per Telegram Bescheid gegeben)."""
    from src import tiktok_uploader as tt
    from src import telegram_sender as tg
    song, short = result["song"], result["short"]
    print("  TikTok ueber Zernio...")
    try:
        info = tt.post_clip(short["video"], tiktok_caption(song, settings),
                            settings,
                            cover_ms=int(short.get("cover_sec", 1.0) * 1000))
    except tt.TikTokUnknown as e:
        # vielleicht schon online: Clip trotzdem schicken, mit Hinweis
        print(f"  TikTok unklar: {e}")
        result["tiktok_problem"] = (f"{e} Bitte erst in TikTok nachsehen, "
                                    "bevor du ihn von Hand postest.")
        _mark_tiktok(state, song, {"status": "unklar", "error": str(e)[:300]})
        return False
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        print(f"  TikTok fehlgeschlagen: {e}")
        result["tiktok_problem"] = str(e)
        _mark_tiktok(state, song, {"status": "failed", "error": str(e)[:300]})
        return False

    print(f"  TikTok: {info['status']} {info.get('url') or ''}")
    _mark_tiktok(state, song, info)
    if tg.enabled():
        lines = [f"\U0001F3AC <b>Auf TikTok gepostet:</b> "
                 f"{tg.esc(song['title'])}"]
        if info.get("url"):
            lines.append(info["url"])
        else:
            lines.append(f"Status: {tg.esc(str(info['status']))} (TikTok "
                         "verarbeitet den Clip noch, der Link steht gleich "
                         "in der App).")
        if short_id:
            lines.append(f"Short: https://youtube.com/shorts/{short_id}")
        try:
            tg.send_message("\n".join(lines))
        except Exception as e:  # noqa: BLE001
            print(f"  Telegram fehlgeschlagen: {e}")
    return True


def upload_short(result: dict, settings: dict, video_id: str | None,
                 state: dict, release: dict | None = None) -> str | None:
    """YouTube Short hochladen. Ist das YouTube-Tageslimit erreicht oder
    lehnt YouTube ab, wird der Short vorgemerkt und spaeter nachgeholt.
    release: GitHub-Release, in dem der Short schon liegt (nachgeholtes
    Lied), sonst wird ein neues angelegt."""
    from src import make_uploader as mu
    song, short = result["song"], result["short"]
    files = [(short["video"], "video/mp4"), (short["thumbnail"], "image/jpeg")]
    if not budget.has_room(1, settings=settings, state=state):
        at = budget.free_at(1, settings=settings, state=state)
        print(f"  YouTube-Tageslimit erreicht, Short kommt ab {budget.fmt(at)}.")
        try:
            rel = release or mu.stash_files(f"{song['id']}-short", files)
        except Exception as e:  # noqa: BLE001
            print(f"  Short konnte nicht gesichert werden: {e}")
            return None
        postpone_short(result, "YouTube-Tageslimit", video_id, state, rel,
                       tried=False)
        return None
    print("  YouTube Short ueber Make...")
    try:
        meta = build_short_metadata(song, settings, video_id)
        if release:
            short_id = mu.upload_from_release(
                release, Path(short["video"]).name,
                Path(short["thumbnail"]).name, meta, f"{song['id']}-short")
        else:
            short_id = mu.upload_via_make(short["video"], short["thumbnail"],
                                          meta, f"{song['id']}-short")
    except mu.UploadFailed as e:
        traceback.print_exc()
        until = budget.block(state, e)
        print(f"  Short-Upload verschoben (naechster Versuch ab "
              f"{budget.fmt(until)}): {e}")
        rel = release or e.release
        if rel:
            postpone_short(result, e, video_id, state, rel, tried=True)
        else:
            songlib.save_state(state)
        return None
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        print(f"  Short-Upload fehlgeschlagen: {e}")
        return None
    songlib.mark_short(state, song, short_id)
    budget.unblock(state)
    songlib.save_state(state)
    return short_id


def publish_short(result: dict, settings: dict, upload: bool,
                  video_id: str | None, state: dict,
                  release: dict | None = None) -> None:
    """Fehler hier stoppen nichts: das Hauptvideo ist dann schon online."""
    short = result.get("short")
    if not short:
        return
    cfg = settings["shorts"]
    short_id = None
    if upload and cfg.get("youtube"):
        short_id = upload_short(result, settings, video_id, state, release)

    # TikTok automatisch (nur bei echtem Upload und mit ZERNIO_API_KEY)
    from src import tiktok_uploader as tt
    if upload and tt.enabled(settings):
        if post_tiktok(result, settings, video_id, short_id, state):
            return
    elif upload and settings.get("tiktok", {}).get("auto_post"):
        print("  TikTok automatisch: ZERNIO_API_KEY fehlt, Clip geht per "
              "Telegram.")

    if cfg.get("telegram"):
        from src import telegram_sender as tg
        if not tg.enabled():
            print("  Telegram ist noch nicht eingerichtet "
                  "(TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID fehlen).")
            return
        try:
            send_tiktok_clip(result, settings, video_id, short_id,
                             result.get("tiktok_problem"))
        except Exception as e:  # noqa: BLE001
            print(f"  Telegram fehlgeschlagen: {e}")


# --------------------------------------------------------------------------

def notify_problem(song: dict, err: str, hint: str) -> None:
    """Kurze Telegram-Meldung, wenn ein Lied nicht fertig wird."""
    from src import telegram_sender as tg
    if not tg.enabled():
        return
    try:
        tg.send_message(f"<b>Lied nicht fertig geworden:</b> "
                        f"{tg.esc(song['title'])}\n{tg.esc(err[:500])}\n\n"
                        f"{tg.esc(hint)}")
    except Exception as e2:  # noqa: BLE001
        print(f"  Telegram fehlgeschlagen: {e2}")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _age(iso: str) -> timedelta:
    return datetime.now(timezone.utc) - datetime.fromisoformat(
        iso.replace("Z", "+00:00"))


def _tg(text_html: str) -> None:
    from src import telegram_sender as tg
    if not tg.enabled():
        return
    try:
        tg.send_message(text_html)
    except Exception as e:  # noqa: BLE001
        print(f"  Telegram fehlgeschlagen: {e}")


def postpone_upload(song: dict, result: dict, err, state: dict,
                    release: dict | None = None, tried: bool = True) -> bool:
    """Fertiges Video (samt Short) im GitHub-Release behalten und spaeter
    hochladen, statt das Lied neu zu erzeugen (YouTube-Tageslimit erreicht
    oder YouTube/Make hat abgelehnt)."""
    from src import make_uploader as mu
    rel = release or getattr(err, "release", None)
    if not rel:
        return False
    now = _now_iso()
    entry = {"kind": "main", "id": song["id"], "title": song["title"],
             "release_id": rel["id"], "tag": rel["tag_name"],
             "video": Path(result["video"]).name,
             "thumbnail": Path(result["thumbnail"]).name,
             "meta": result["meta"], "since": now,
             "last_try": now if tried else None, "tries": 1 if tried else 0,
             "error": str(err)[:300]}
    short = result.get("short")
    if short:
        try:
            mu.attach_files(rel, [(short["video"], "video/mp4"),
                                  (short["thumbnail"], "image/jpeg")])
            entry["short"] = {
                "video": Path(short["video"]).name,
                "thumbnail": Path(short["thumbnail"]).name,
                "duration": short["duration"], "width": short["width"],
                "height": short["height"],
                "cover_sec": short.get("cover_sec", 1.0)}
        except Exception as e:  # noqa: BLE001
            print(f"  Short konnte nicht gesichert werden: {e}")
    state.setdefault("pending_uploads", []).append(entry)
    songlib.save_state(state)
    return True


def postpone_short(result: dict, err, video_id: str | None, state: dict,
                   rel: dict, tried: bool = True) -> None:
    """Short vormerken und spaeter hochladen."""
    now = _now_iso()
    short = result["short"]
    state.setdefault("pending_uploads", []).append({
        "kind": "short", "id": result["song"]["id"],
        "title": f"{result['song']['title']} (Short)",
        "release_id": rel["id"], "tag": rel["tag_name"],
        "video": Path(short["video"]).name,
        "thumbnail": Path(short["thumbnail"]).name,
        "video_id": video_id, "since": now,
        "last_try": now if tried else None, "tries": 1 if tried else 0,
        "error": str(err)[:300]})
    songlib.save_state(state)


KIND_ORDER = {"story": 0, "main": 1, "short": 2}
MAX_PENDING_TRIES = 8


def _drop_release(release: dict, state: dict) -> None:
    """Release loeschen, wenn kein vorgemerkter Upload es mehr braucht."""
    from src import make_uploader as mu
    if any(p.get("release_id") == release["id"]
           for p in state.get("pending_uploads", [])):
        return
    mu.delete_release(release)


def _finish_story(entry: dict, video_id: str | None) -> None:
    """Nachgeholte Geschichte in stories/_status.json eintragen."""
    from src import story_meta as sm
    from src import telegram_sender as tg
    status = sm.load_status()
    st = status["episodes"].setdefault(
        entry["id"], {"title": entry.get("story_title", entry["title"])})
    st.update({"uploaded": True, "video_id": video_id,
               "privacy": entry["meta"].get("privacy_status"),
               "playlist_id": entry["meta"].get("playlist_id"),
               "uploaded_at": sm.now_iso()})
    if entry.get("duration_sec"):
        st["duration_sec"] = entry["duration_sec"]
    st.pop("queued", None)
    st.pop("error", None)
    sm.save_status(status)
    _tg(f"<b>Neue Geschichte online:</b> {tg.esc(entry['title'])}"
        + (f"\nhttps://youtu.be/{video_id}" if video_id else ""))


def _give_up(entry: dict, song: dict, state: dict, err) -> None:
    """Nach vielen echten Fehlversuchen (nicht wegen des Tageslimits
    uebersprungen) aufgeben, damit nichts dauerhaft blockiert."""
    from src import telegram_sender as tg
    state["pending_uploads"].remove(entry)
    if entry.get("kind", "main") == "main":
        songlib.mark_failed(state, song, f"Upload: {err}")
    songlib.save_state(state)
    _tg(f"<b>Upload aufgegeben:</b> {tg.esc(entry['title'])}\n"
        f"YouTube hat {entry.get('tries')} Versuche abgelehnt "
        f"({tg.esc(str(err)[:200])}). Sag Claude Bescheid.")


def process_pending(state: dict, settings: dict,
                    catalog: list[dict]) -> tuple[int, bool]:
    """Vorgemerkte Uploads hochladen (fertige Videos, ohne Neuerzeugung),
    sobald das YouTube-Tageslimit wieder Platz hat. Reihenfolge:
    Geschichten, dann Lieder, dann Shorts.
    Gibt (nachgeholte Lieder, es_wartet_noch_etwas) zurueck."""
    from src import make_uploader as mu
    from src import telegram_sender as tg
    pend = state.get("pending_uploads") or []
    pend.sort(key=lambda e: (KIND_ORDER.get(e.get("kind", "main"), 1),
                             e.get("since", "")))
    done = 0
    for entry in list(pend):
        if entry.get("last_try") and \
                _age(entry["last_try"]) < timedelta(minutes=50):
            print(f"'{entry['title']}' wurde vor kurzem versucht, warte noch.")
            continue
        if not budget.has_room(1, settings=settings, state=state):
            at = budget.free_at(1, settings=settings, state=state)
            print(f"YouTube-Tageslimit erreicht: {len(pend)} fertige(s) "
                  f"Video(s) warten, naechster freier Platz ab "
                  f"{budget.fmt(at)}.")
            break
        kind = entry.get("kind", "main")
        song = next((s for s in catalog if s["id"] == entry["id"]),
                    {"id": entry["id"], "title": entry["title"]})
        entry["tries"] = entry.get("tries", 0) + 1
        entry["last_try"] = _now_iso()
        print(f"Vorgemerkter Upload: {entry['title']} "
              f"(Versuch {entry['tries']})...")
        try:
            release = mu.get_release(entry["release_id"])
        except Exception as e:  # noqa: BLE001
            # Release weg (geloescht): Lied wird spaeter normal neu erzeugt
            print(f"  Gespeichertes Video nicht mehr da ({e}), Eintrag "
                  "entfernt.")
            pend.remove(entry)
            songlib.save_state(state)
            continue
        try:
            if kind == "short":
                meta = build_short_metadata(song, settings,
                                            entry.get("video_id"))
                upload_id = f"{entry['id']}-short"
            else:
                meta, upload_id = entry["meta"], entry["id"]
            vid = mu.upload_from_release(release, entry["video"],
                                         entry["thumbnail"], meta, upload_id)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            entry["error"] = str(e)[:300]
            if entry["tries"] >= MAX_PENDING_TRIES:
                _give_up(entry, song, state, e)
                _drop_release(release, state)
                continue
            until = budget.block(state, e)
            print(f"  YouTube nimmt gerade nichts an, naechster Versuch ab "
                  f"{budget.fmt(until)}.")
            if _age(entry["since"]) > timedelta(hours=48) \
                    and not entry.get("warned"):
                entry["warned"] = True
                _tg(f"<b>YouTube nimmt seit 2 Tagen keine Uploads an.</b>\n"
                    f"{len(pend)} fertige(s) Video(s) warten, z. B. "
                    f"{tg.esc(entry['title'])}. Sie sind gespeichert und gehen "
                    "automatisch raus, sobald YouTube wieder annimmt. Bitte "
                    "im YouTube Studio nachsehen, ob der Kanal eine "
                    "Upload-Sperre oder einen Hinweis hat.\n"
                    f"Letzter Fehler: {tg.esc(str(e)[:200])}")
            songlib.save_state(state)
            break
        pend.remove(entry)
        budget.unblock(state)
        if kind == "short":
            songlib.mark_short(state, song, vid)
            songlib.save_state(state)
            print(f"  Short nachgeholt: https://youtube.com/shorts/{vid}")
            _drop_release(release, state)
            continue
        if kind == "story":
            songlib.save_state(state)
            _finish_story(entry, vid)
            print(f"  Geschichte nachgeholt: https://youtu.be/{vid}")
            _drop_release(release, state)
            continue
        songlib.mark_published(state, song, vid)
        songlib.save_state(state)
        done += 1
        _tg(f"<b>Neu online:</b> {tg.esc(entry['title'])}"
            + (f"\nhttps://youtu.be/{vid}" if vid else ""))
        sh = entry.get("short")
        if sh and song.get("sections"):
            try:
                tmp = OUTPUT_DIR / f"pending-{entry['id']}"
                v = mu.download_asset(release, sh["video"], tmp / sh["video"])
                t = mu.download_asset(release, sh["thumbnail"],
                                      tmp / sh["thumbnail"])
                publish_short({"song": song, "short": {
                    "video": v, "thumbnail": t, "duration": sh["duration"],
                    "width": sh["width"], "height": sh["height"],
                    "cover_sec": sh.get("cover_sec", 1.0)}},
                    settings, True, vid, state, release=release)
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                print(f"  Short zum nachgeholten Lied fehlgeschlagen: {e}")
        _drop_release(release, state)
    return done, bool(state.get("pending_uploads"))


def run_long_videos(settings: dict, state: dict, catalog: list[dict]) -> int:
    """Faellige lange Videos bauen und hochladen (src/weekly.py). Fehler
    stoppen das Lied des Tages nicht. Gibt die Zahl der Uploads zurueck."""
    from src import compilation, lullaby, weekly
    done = 0
    try:
        if compilation.run_if_due(settings, state, catalog, OUTPUT_DIR):
            done += 1
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        print(f"Sonder-Sammelvideo uebersprungen: {e}")
    if weekly.recent_attempt(state, datetime.now(timezone.utc)):
        return done
    runners = {"compilation": compilation.run_weekly,
               "lullaby": lullaby.run_weekly}
    for kind, reason in weekly.due_kinds(settings, state):
        if not budget.has_room(1, settings=settings, state=state):
            at = budget.free_at(1, settings=settings, state=state)
            print(f"{reason} Aber YouTube-Tageslimit, ab {budget.fmt(at)}.")
            break
        print(f"\n{reason}")
        try:
            if runners[kind](settings, state, catalog, OUTPUT_DIR):
                done += 1
                budget.unblock(state)
                songlib.save_state(state)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            print(f"Langes Video ({kind}) uebersprungen: {e}")
            from src.make_uploader import UploadFailed
            if isinstance(e, UploadFailed):
                budget.block(state, e)
                songlib.save_state(state)
            _tg(f"<b>Langes Video ({kind}) nicht fertig:</b> "
                f"{str(e)[:300]}")
    return done


def weekly_probe(kind: str, settings: dict, state: dict,
                 catalog: list[dict]) -> int:
    """Langes Video zur Kontrolle bauen: kein Upload, kein Eintrag in
    published.json. Ergebnis in assets/output/<art>-...-probe/ (der Workflow
    sichert *.mp4, *.jpg und youtube.json 2 Tage als Artifact)."""
    from src import compilation, lullaby
    builders = {"compilation": compilation.build_weekly,
                "lullaby": lullaby.build,
                "sunday": compilation.build_sunday}
    if kind not in builders:
        print(f"Probe: unbekannte Art '{kind}' (compilation, lullaby oder "
              "sunday).")
        return 1
    res = builders[kind](settings, state, catalog, OUTPUT_DIR, tag="-probe")
    if not res:
        print("Probe: kein Video gebaut (siehe Meldungen oben).")
        return 1
    (res["work"] / "probe.json").write_text(json.dumps(
        {"songs": res["songs"], "title": res["meta"]["title"],
         "video": str(res["video"]), "thumbnail": str(res["thumb"])},
        indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Probe fertig: {res['video']} / {res['thumb']} "
          "(kein Upload, kein Eintrag).")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--count", type=int, default=None,
                    help="Anzahl Videos in diesem Lauf")
    ap.add_argument("--song", help="Nur diese Song-ID")
    ap.add_argument("--no-upload", action="store_true")
    ap.add_argument("--demo", action="store_true",
                    help="Probelauf ohne APIs (keine Kosten, kein Upload)")
    args = ap.parse_args()

    load_secrets_env()
    settings = load_settings()
    count = (args.count if args.count is not None
             else settings["videos_per_run"])

    if (args.song or "").strip().lower() == "auto":
        # Start ueber den Zeitplan (Make): nur produzieren, wenn faellig
        sys.path.insert(0, str(Path(__file__).resolve().parent / "scripts"))
        from check_due import is_due
        due, reason, due_count = is_due()
        print(f"Zeitplan: {reason}")
        if not due:
            return 0
        args.song = None
        count = args.count if args.count is not None else due_count
    upload = not (args.no_upload or args.demo)
    catalog = songlib.load_catalog()
    state = songlib.load_state()

    # Probe eines langen Videos: --song weekly-probe:compilation oder
    # weekly-probe:lullaby. Nur bauen, kein Upload, kein Eintrag.
    if (args.song or "").strip().lower().startswith("weekly-probe:"):
        return weekly_probe(args.song.split(":", 1)[1].strip().lower(),
                            settings, state, catalog)

    # Probe eines einzelnen Liedes: --song song-probe:<song-id> (auch ueber
    # "Run workflow", Feld song). Erzeugt Gesang, Bilder, Video, Thumbnail
    # und youtube.json (Ergebnis 2 Tage unter Artifacts). Kein Upload, kein
    # Lieder-Archiv, kein Short/Telegram, kein Eintrag in published.json.
    if (args.song or "").strip().lower().startswith("song-probe:"):
        sid = args.song.split(":", 1)[1].strip()
        song = next((s for s in catalog if s["id"] == sid), None)
        if not song:
            print(f"Probe: Song-ID '{sid}' nicht gefunden.")
            return 1
        probe_settings = json.loads(json.dumps(settings))
        probe_settings.setdefault("shorts", {})["enabled"] = False
        result = produce(song, probe_settings, args.demo)
        print(f"Probe fertig (kein Upload): {result['video']}, "
              f"{result['thumbnail']}")
        return 0

    # Probe eines Sonder-Sammelvideos: --song compilation-probe:<key>
    # (auch ueber "Run workflow", Feld song). Nur bauen, kein Upload,
    # kein Eintrag in published.json, siehe src/compilation.py -> probe()
    if (args.song or "").strip().lower().startswith("compilation-probe:"):
        from src import compilation
        key = compilation.probe_key(args.song)
        if not key:
            print("Probe: Special-Key fehlt (compilation-probe:<key>).")
            return 1
        return compilation.probe(settings, catalog, OUTPUT_DIR, key)

    # Erst verschobene Uploads nachholen (fertige Videos, kostet nichts)
    if upload and not args.song:
        from src.make_uploader import cleanup_old_releases
        cleanup_old_releases(keep_ids={p["release_id"] for p in
                                       state.get("pending_uploads", [])})
        caught_up, waiting = process_pending(state, settings, catalog)
        if waiting:
            print("Es warten noch fertige Videos auf einen freien Platz bei "
                  "YouTube. Kein neues Video in diesem Lauf (spart Kosten).")
            return 0
        count = max(0, count - caught_up)

        # Lange Videos (Samstag Sammelvideo, Sonntag Schlaflied-Video,
        # src/weekly.py). Kosten keine Musik-Guthaben, nur ein Gemini-Bild
        # und einen Upload-Platz. Zusaetzlich zum Lied des Tages.
        run_long_videos(settings, state, catalog)

    if upload and not args.song and count == 0:
        print("\nFertig: kein neues Lied in diesem Lauf.")
        return 0

    # YouTube-Tageslimit: neues Lied nur, wenn Video und Short Platz haben
    needed = 2 if settings.get("shorts", {}).get("youtube") else 1
    if upload and not args.song and not budget.has_room(
            needed, settings=settings, state=state):
        at = budget.free_at(needed, settings=settings, state=state)
        print(f"YouTube-Tageslimit: {len(budget.recent(state=state))} Uploads "
              f"in 24 Stunden. Neues Lied ab {budget.fmt(at)}.")
        return 0

    # Vorrat auffuellen
    pending = songlib.pending_songs(catalog, state)
    sw = settings.get("songwriter", {})
    if (not args.song and not args.demo and sw.get("enabled")
            and len(pending) < sw.get("min_queue", 6)):
        print(f"Nur noch {len(pending)} Lieder im Vorrat, schreibe neue...")
        from src.song_writer import write_songs
        write_songs(settings, [s["title"] for s in catalog],
                    sw.get("batch_size", 6))
        catalog = songlib.load_catalog()
        pending = songlib.pending_songs(catalog, state)

    if args.song:
        queue = [s for s in catalog if s["id"] == args.song]
        if not queue:
            print(f"Song-ID '{args.song}' nicht gefunden.")
            return 1
    else:
        queue = pending
    if not queue:
        print("Keine unveroeffentlichten Lieder mehr vorhanden.")
        return 1

    done, attempts, failures, postponed = 0, 0, 0, False
    for song in queue:
        if done >= count or attempts >= count + 2:
            break
        if done and upload and not budget.has_room(
                needed, settings=settings, state=state):
            print("YouTube-Tageslimit erreicht, weitere Lieder spaeter.")
            break
        attempts += 1
        if not args.demo:
            songlib.mark_attempt(state, song)
            songlib.save_state(state)
        try:
            result = produce(song, settings, args.demo)
        except songlib.SongError as e:
            # Problem mit genau diesem Lied -> ueberspringen, naechstes Lied
            print(f"  Uebersprungen: {e}")
            songlib.mark_failed(state, song, str(e))
            songlib.save_state(state)
            failures += 1
            continue
        except Exception as e:  # noqa: BLE001
            # Allgemeiner Fehler (API-Key, Guthaben, Netzwerk): abbrechen,
            # statt weitere Lieder zu versuchen und dabei Geld zu verbrauchen
            traceback.print_exc()
            print(f"  Abbruch bei '{song['title']}': {e}")
            if not args.demo:
                low = str(e).lower()
                if "credit" in low or "quota" in low:
                    hint = ("Guthaben aufgebraucht. Bilder: Gemini "
                            "(aistudio.google.com → Billing), Texte: OpenAI "
                            "platform.openai.com → Billing (ElevenLabs: "
                            "elevenlabs.io → Abo). Danach läuft alles von "
                            "selbst weiter.")
                else:
                    hint = "Der nächste Lauf versucht es automatisch erneut."
                notify_problem(song, str(e), hint)
            failures += 1
            break

        if not args.demo:
            # Fertiges Video fuer spaetere Sammelvideos aufbewahren
            try:
                from src import compilation
                compilation.add_to_library(song["id"], result["video"],
                                           result["thumbnail"])
            except Exception as e:  # noqa: BLE001
                print(f"  Lieder-Archiv: {e}")

        if upload:
            print("[7/7] Upload ueber Make...")
            from src import make_uploader as mu
            try:
                vid = mu.upload_via_make(result["video"], result["thumbnail"],
                                         result["meta"], song["id"])
                songlib.mark_published(state, song, vid)
                budget.unblock(state)
                songlib.save_state(state)
            except mu.UploadFailed as e:
                traceback.print_exc()
                until = budget.block(state, e)
                if postpone_upload(song, result, e, state):
                    # Keine Fehlermeldung: das Video ist gespeichert und geht
                    # automatisch raus, sobald YouTube wieder Platz hat
                    print(f"  Upload verschoben (YouTube-Tageslimit?), "
                          f"naechster Versuch ab {budget.fmt(until)}.")
                    postponed = True
                else:
                    songlib.mark_failed(state, song, f"Upload: {e}")
                    songlib.save_state(state)
                    notify_problem(song, f"Upload: {e}", "Sag Claude "
                                   "Bescheid.")
                    failures += 1
                break
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                # Nicht automatisch neu erzeugen (kostet Geld): als
                # fehlgeschlagen markieren; zum erneuten Versuch den Eintrag
                # aus "failed" in config/published.json loeschen.
                songlib.mark_failed(state, song, f"Upload: {e}")
                songlib.save_state(state)
                notify_problem(song, f"Upload: {e}", "Das Lied steht jetzt "
                               "unter failed in config/published.json und wird "
                               "nicht automatisch wiederholt. Sag Claude "
                               "Bescheid.")
                failures += 1
                break
            publish_short(result, settings, True, vid, state)
        else:
            print(f"[7/7] Kein Upload. Ergebnis: {result['video']}")
            if result.get("short"):
                print(f"  Short: {result['short']['video']}")
            if not args.demo:
                publish_short(result, settings, False, None, state)
        done += 1

    print(f"\nFertig: {done} Video(s), {failures} Problem(e)"
          + (", Upload verschoben." if postponed else "."))
    return 0 if (done or postponed) and not failures else 1


if __name__ == "__main__":
    sys.exit(main())
