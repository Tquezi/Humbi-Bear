"""
story_pipeline.py
-----------------
Erzeugt eine Folge der Serie "Tiny Tune Bear Stories" und laedt sie hoch.

  python story_pipeline.py                 naechste offene Folge
  python story_pipeline.py --episode ep002 genau diese Folge
  python story_pipeline.py --no-upload     nur erzeugen (Video unter Artifacts)
  python story_pipeline.py --demo          Probelauf ohne APIs und ohne Kosten

Feld "song" = auto (Make-Zeitplan): naechste offene Folge, aber hoechstens
eine in 36 Stunden. Sind keine Drehbuecher mehr da, kommt ein Telegram-Hinweis.

Im Workflow (Aufgabe "story") werden die Felder "song" (Folge, z. B. ep002)
und "upload" ueber SONG_ID und DO_UPLOAD gelesen.

Ablauf:
  [1/6] Stimmen (ElevenLabs, mit Zeitstempeln)
  [2/6] Figuren-Vorlagen (einmalig) und Szenenbilder (Gemini)
  [3/6] Musikteppich (einmalig je Stimmung, ElevenLabs)
  [4/6] Zeitleiste, Ton und Untertitel
  [5/6] Video in Full HD + Thumbnail
  [6/6] Upload ueber Make (Sichtbarkeit laut settings.json, in die Playlist) + Telegram
"""

import argparse
import json
import os
import sys
import traceback
from pathlib import Path

import requests

from src.config import OUTPUT_DIR, load_settings
from src.secrets_env import load_secrets_env
from src import story_meta as sm

MAX_ATTEMPTS = 3


def produce(ep: dict, settings: dict, demo: bool) -> dict:
    from src.story_art import characters_sheet, scene_images
    from src.story_music import music_bed
    from src.story_video import (build_story_ass, build_timeline, mix_audio,
                                 render_story)
    from src.story_voice import speak_episode
    from src.thumbnail_generator import generate_thumbnail

    work = OUTPUT_DIR / f"story-{ep['id']}"
    work.mkdir(parents=True, exist_ok=True)

    # Bilder zuerst: ist das Bild-Guthaben leer, bricht der Lauf ab,
    # bevor ElevenLabs-Guthaben fuer die Stimmen verbraucht wird.
    print("[1/6] Bilder...")
    art = scene_images(ep, settings, work / "images", demo)

    sheet = None
    if art["new_characters"]:
        sheet = characters_sheet(settings, art["refs"], art["new_characters"],
                                 work / "neue_figuren.jpg")
        if not demo:
            send_characters(sheet, art["new_characters"], settings)

    print("[2/6] Stimmen...")
    voices = speak_episode(ep, settings, work / "voice", demo)

    print("[3/6] Musik...")
    bed = music_bed(ep.get("music_mood", "gentle"), settings, demo)
    notes = list(art["notes"])
    if bed is None and settings["stories"].get("music", {}).get("enabled",
                                                                True):
        notes.append("Ohne Musikteppich (Musik konnte nicht erzeugt werden).")

    print("[4/6] Zeitleiste, Ton und Untertitel...")
    timeline = build_timeline(ep, voices, settings)
    audio = mix_audio(timeline, bed, settings, work)
    ass = build_story_ass(timeline["sub_lines"], settings, work / "subs.ass")

    print("[5/6] Video und Thumbnail...")
    video = render_story(ep, timeline, art["scenes"], audio, ass, settings,
                         work / f"{ep['id']}.mp4")
    base = art["thumbnail"] or art["scenes"][min(art["scenes"])]
    thumb = generate_thumbnail(base, ep["title"], settings,
                               work / "thumbnail.jpg")

    meta = sm.build_story_metadata(ep, settings)
    (work / "youtube.json").write_text(json.dumps(meta, indent=2,
                                                  ensure_ascii=False),
                                       encoding="utf-8")
    return {"video": video, "thumbnail": thumb, "meta": meta,
            "duration": timeline["duration"], "notes": notes,
            "new_characters": art["new_characters"], "sheet": sheet}


def _mmss(sec: float) -> str:
    sec = int(round(sec))
    return f"{sec // 60}:{sec % 60:02d}"


def notify(ep: dict, result: dict, settings: dict, video_id: str | None,
           uploaded: bool) -> None:
    from src import telegram_sender as tg
    if not tg.enabled():
        return
    esc = tg.esc
    try:
        privacy = result["meta"].get("privacy_status", "private")
        lines = [f"<b>Geschichte Folge {ep['episode']}:</b> "
                 f"{esc(ep['title'])}",
                 f"Länge: {_mmss(result['duration'])} min"]
        if uploaded and video_id:
            lines.append(f"https://youtu.be/{video_id}")
        elif uploaded:
            lines.append("An Make übergeben, der Link steht gleich im "
                         "YouTube Studio.")
        else:
            lines.append("Nicht hochgeladen. Das Video liegt im GitHub-Lauf "
                         "unter Artifacts.")
        if uploaded and privacy == "private":
            lines.append("\nDie Folge ist <b>privat</b>. Bitte ansehen und, "
                         "wenn alles passt, im YouTube Studio auf "
                         "„Öffentlich“ stellen.")
        if uploaded and not result["meta"].get("playlist_id"):
            lines.append("Hinweis: Es ist noch keine Playlist eingetragen.")
        for n in result.get("notes", []):
            lines.append(f"Hinweis: {esc(n)}")
        left = result.get("scripts_left")
        if left is not None and left <= 1:
            lines.append(f"\nNoch {left} fertige(s) Drehbuch übrig. Sag Claude "
                         "Bescheid, dann schreibt er die nächsten Folgen.")
        tg.send_photo(result["thumbnail"], "\n".join(lines))
    except Exception as e:  # noqa: BLE001
        print(f"  Telegram-Hinweis fehlgeschlagen: {e}")


def send_characters(sheet, keys: list[str], settings: dict) -> None:
    """Neue Figuren-Vorlagen sofort zeigen (auch wenn der Lauf spaeter
    scheitert, sind sie dann schon gespeichert)."""
    from src import telegram_sender as tg
    if not tg.enabled():
        return
    from src.story_art import display_name
    names = ", ".join(display_name(settings, k) for k in keys)
    try:
        tg.send_photo(sheet, f"<b>Neue Figuren-Vorlagen:</b> {tg.esc(names)}\n"
                      "So sehen sie ab jetzt in jeder Folge aus. Wenn dir eine "
                      "nicht gefällt, sag Claude Bescheid.")
    except Exception as e:  # noqa: BLE001
        print(f"  Telegram-Hinweis fehlgeschlagen: {e}")


def notify_no_scripts() -> None:
    from src import telegram_sender as tg
    if not tg.enabled():
        return
    try:
        tg.send_message("<b>Geschichten:</b> Es sind keine fertigen Drehbücher "
                        "mehr übrig. Sag Claude Bescheid, dann schreibt er die "
                        "nächsten Folgen.")
    except Exception as e:  # noqa: BLE001
        print(f"  Telegram-Hinweis fehlgeschlagen: {e}")


def queue_story(ep: dict, result: dict, rel: dict, state: dict, err,
                tried: bool) -> None:
    """Fertige Folge vormerken. run_pipeline.py (process_pending) laedt sie
    hoch, sobald YouTube wieder Platz hat, und traegt sie dann in
    stories/_status.json ein."""
    from src import songs as songlib
    now = sm.now_iso()
    state.setdefault("pending_uploads", []).append({
        "kind": "story", "id": ep["id"], "episode": ep["episode"],
        "story_title": ep["title"],
        "title": f"Geschichte Folge {ep['episode']}: {ep['title']}",
        "release_id": rel["id"], "tag": rel["tag_name"],
        "video": Path(result["video"]).name,
        "thumbnail": Path(result["thumbnail"]).name,
        "meta": result["meta"],
        "duration_sec": round(result["duration"], 1),
        "since": now, "last_try": now if tried else None,
        "tries": 1 if tried else 0, "error": str(err)[:300]})
    songlib.save_state(state)


def missing_voices(ep: dict, settings: dict) -> list[str]:
    """Sprecher der Folge, fuer die es in settings.json noch keine Stimme
    gibt (neue Figur, Casting noch offen)."""
    have = set(settings["stories"].get("voices", {}))
    speakers = {line["speaker"] for scene in ep["scenes"]
                for line in scene["lines"]}
    return sorted(speakers - have)


def notify_missing_voices(ep: dict, names: str) -> None:
    from src import telegram_sender as tg
    if not tg.enabled():
        return
    try:
        tg.send_message(
            f"\U0001F399 <b>Folge {ep['episode']} wartet auf eine Stimme</b>\n"
            f"{tg.esc(ep['title'])}: fuer <b>{tg.esc(names)}</b> gibt es noch "
            "keine Stimme.\n\nBitte auf GitHub unter Actions → Publish Tiny "
            "Tune Bear → Run workflow die Aufgabe <b>casting</b> starten. "
            "Danach kommen Hörproben per Telegram; schreib Claude deine Wahl. "
            "Die Folge entsteht dann beim nächsten Termin automatisch.")
    except Exception as e:  # noqa: BLE001
        print(f"  Telegram-Hinweis fehlgeschlagen: {e}")


def notify_error(ep: dict, err: str) -> None:
    from src import telegram_sender as tg
    if not tg.enabled():
        return
    try:
        tg.send_message(f"<b>Geschichte Folge {ep['episode']} "
                        f"fehlgeschlagen</b>\n{tg.esc(err[:800])}")
    except Exception as e:  # noqa: BLE001
        print(f"  Telegram-Hinweis fehlgeschlagen: {e}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--episode", help="z. B. ep002 oder 2")
    ap.add_argument("--no-upload", action="store_true")
    ap.add_argument("--demo", action="store_true",
                    help="Probelauf ohne APIs (keine Kosten, kein Upload)")
    args = ap.parse_args()

    load_secrets_env()
    settings = load_settings()
    # Geschichten pausiert (Owner 28.12.2026): ein Schalter in
    # settings.json -> stories.enabled. false = keine Folge wird erzeugt
    # oder hochgeladen, egal wer den Lauf startet (Make, Zeitplan, Hand).
    if not settings.get("stories", {}).get("enabled", True) and not args.demo:
        print("Geschichten sind pausiert (settings.json -> stories.enabled "
              "= false). Keine Folge erzeugt.")
        return 0
    episodes = sm.load_episodes()
    status = sm.load_status()

    wanted = args.episode or os.environ.get("SONG_ID", "").strip()
    scheduled = wanted.lower() == "auto"
    if scheduled:
        # Start ueber den Make-Zeitplan: hoechstens eine Folge in 36 Stunden
        wanted = ""
        last = max((v.get("uploaded_at", "") for v in status["episodes"].values()),
                   default="")
        if last and sm.hours_since(last) < 36:
            print(f"Zeitplan: letzte Folge vor {sm.hours_since(last):.0f} h "
                  "hochgeladen, heute keine neue.")
            return 0
        from src import songs as songlib
        if any(p.get("kind") == "story" for p in
               songlib.load_state().get("pending_uploads", [])):
            print("Zeitplan: eine fertige Folge wartet noch auf einen freien "
                  "YouTube-Platz (Tageslimit), heute keine neue.")
            return 0
    if wanted:
        ep = sm.find_episode(episodes, wanted)
        if not ep:
            print(f"Folge '{wanted}' nicht gefunden (z. B. ep002 oder 2).")
            return 1
    else:
        ep = sm.next_episode(episodes, status)
        if not ep:
            print("Keine offene Folge mehr vorhanden.")
            if not args.demo:
                notify_no_scripts()
            return 0
    upload = not (args.no_upload or args.demo
                  or os.environ.get("DO_UPLOAD", "").lower() == "false")
    print(f"Folge {ep['episode']}: {ep['title']} ({ep['id']}), "
          f"Upload: {'ja' if upload else 'nein'}")

    # Neue Figuren brauchen zuerst eine Stimme (Casting). Vorher pruefen,
    # damit keine Bilder umsonst erzeugt werden und kein Versuch zaehlt.
    missing = missing_voices(ep, settings)
    if missing:
        names = ", ".join(settings["stories"]["characters"]
                          .get(k, {}).get("name", k) for k in missing)
        if args.demo:
            print(f"  Probelauf: Platzhalter-Stimme fuer {names}.")
            for k in missing:
                settings["stories"].setdefault("voices", {})[k] = f"demo-{k}"
        else:
            msg = (f"Folge {ep['episode']} ({ep['title']}) wartet: fuer "
                   f"{names} gibt es noch keine Stimme.")
            print(msg)
            notify_missing_voices(ep, names)
            return 0

    st = status["episodes"].setdefault(ep["id"], {"title": ep["title"]})
    if upload:
        # Nach 3 fehlgeschlagenen Laeufen nicht automatisch weiter probieren
        # (kostet jedes Mal Geld). Manuell mit Folgen-Angabe geht es immer.
        if not wanted and st.get("attempts", 0) >= MAX_ATTEMPTS:
            msg = (f"Folge {ep['episode']} ist {st['attempts']}x "
                   "fehlgeschlagen und wird nicht automatisch wiederholt. "
                   "Bitte den Fehler pruefen und die Folge im Feld 'song' "
                   f"angeben ({ep['id']}).")
            print(msg)
            notify_error(ep, msg)
            return 1
        st["attempts"] = st.get("attempts", 0) + 1
        st["last_attempt"] = sm.now_iso()
        sm.save_status(status)

    try:
        result = produce(ep, settings, args.demo)
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        if not args.demo:
            st["error"] = str(e)[:500]
            sm.save_status(status)
            notify_error(ep, str(e))
        return 1

    video_id = None
    queued = False
    if upload:
        print("[6/6] Upload ueber Make...")
        from src import make_uploader as mu
        from src import songs as songlib
        from src import upload_budget as budget
        state = songlib.load_state()
        mu.cleanup_old_releases(keep_ids={
            p["release_id"] for p in state.get("pending_uploads", [])})
        try:
            if not budget.has_room(1, settings=settings, state=state):
                # YouTube-Tageslimit erreicht: fertige Folge sichern, der
                # naechste Lauf mit freiem Platz laedt sie hoch
                at = budget.free_at(1, settings=settings, state=state)
                print("  YouTube-Tageslimit erreicht, die Folge wird ab "
                      f"{budget.fmt(at)} automatisch hochgeladen.")
                rel = mu.stash_files(ep["id"], [
                    (result["video"], "video/mp4"),
                    (result["thumbnail"], "image/jpeg")])
                queue_story(ep, result, rel, state, "YouTube-Tageslimit",
                            tried=False)
                queued = True
            else:
                video_id = mu.upload_via_make(result["video"],
                                              result["thumbnail"],
                                              result["meta"], ep["id"])
        except requests.Timeout:
            # Make hat das Video bekommen, aber nicht rechtzeitig geantwortet.
            # Nicht nochmal hochladen (sonst doppelt), im Studio pruefen.
            print("  Make antwortet nicht rechtzeitig, Upload laeuft dort "
                  "vermutlich weiter.")
            video_id = None
            result["notes"].append("Make hat nicht rechtzeitig geantwortet. "
                                   "Bitte im YouTube Studio prüfen, ob die "
                                   "Folge da ist.")
        except mu.UploadFailed as e:
            # YouTube lehnt ab (meist Tageslimit): Folge nicht neu erzeugen,
            # sondern spaeter aus dem Release hochladen
            traceback.print_exc()
            if not e.release:
                st["error"] = f"Upload: {e}"[:500]
                sm.save_status(status)
                notify_error(ep, f"Upload: {e}")
                return 1
            until = budget.block(state, e)
            queue_story(ep, result, e.release, state, e, tried=True)
            print(f"  Upload verschoben, naechster Versuch ab "
                  f"{budget.fmt(until)}.")
            queued = True
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            st["error"] = f"Upload: {e}"[:500]
            sm.save_status(status)
            notify_error(ep, f"Upload: {e}")
            return 1
    if upload and queued:
        st["queued"] = True
        st.pop("error", None)
        sm.save_status(status)
        print(f"\nFertig: Folge {ep['episode']} erzeugt, wartet auf "
              "YouTube-Upload.")
        return 0
    if upload:
        st.update({"uploaded": True, "video_id": video_id,
                   "privacy": result["meta"]["privacy_status"],
                   "playlist_id": result["meta"].get("playlist_id"),
                   "uploaded_at": sm.now_iso(),
                   "duration_sec": round(result["duration"], 1)})
        st.pop("error", None)
        sm.save_status(status)
    else:
        print(f"[6/6] Kein Upload. Ergebnis: {result['video']}")
        if not args.demo:
            st["produced_at"] = sm.now_iso()
            st.pop("error", None)
            sm.save_status(status)

    if not args.demo:
        result["scripts_left"] = sum(
            1 for e in episodes
            if not status["episodes"].get(e["id"], {}).get("uploaded"))
        notify(ep, result, settings, video_id, upload)
    print(f"\nFertig: Folge {ep['episode']} ({_mmss(result['duration'])} min)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
