"""
make_casting.py
---------------
Finn-Entwürfe und Stimmproben für die Geschichten-Serie erzeugen und per
Telegram schicken. Start über GitHub: Actions -> Publish Tiny Tune Bear ->
Run workflow -> Aufgabe "casting".

  python make_casting.py           # echt (OpenAI-Bilder + ElevenLabs-Stimmen)
  python make_casting.py --demo    # Aufbau testen, ohne APIs
"""

import argparse
import json
import subprocess
import sys

from PIL import Image

from src import casting
from src.config import load_settings, resolve
from src.secrets_env import load_secrets_env


def demo(settings: dict) -> dict:
    casting.OUT_DIR.mkdir(parents=True, exist_ok=True)
    bear = Image.open(resolve("assets/brand/bear_full.png")).convert("RGBA")
    paths = {}
    for k, letter in enumerate("ABCD"):
        img = bear.copy()
        r, g, b, a = img.split()
        img = Image.merge("RGBA", (r.point(lambda v: min(255, v + 60)), g,
                                   b.point(lambda v: v // 2), a))
        p = casting.OUT_DIR / f"finn_{letter}.png"
        img.save(p)
        paths[letter] = p
    prev = casting.finn_preview(paths, settings)
    vdir = casting.OUT_DIR / "stimmen"
    vdir.mkdir(exist_ok=True)
    voices = {}
    for role in casting.ROLES:
        cands = []
        for letter in "ABC":
            p = vdir / f"{role['key']}_{letter}.mp3"
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                            "sine=frequency=440:duration=2", str(p)], check=True)
            cands.append({"letter": letter, "voice_id": f"demo-{role['key']}-{letter}",
                          "name": f"Demo {letter}", "accent": "american", "age": "young",
                          "gender": "female", "file": str(p.relative_to(casting.OUT_DIR)),
                          "source": "demo"})
        voices[role["key"]] = {"name": role["name"], "line": role["line"], "candidates": cands}
    out = {"finn": {k: str(v.relative_to(casting.OUT_DIR)) for k, v in paths.items()},
           "finn_preview": str(prev.relative_to(casting.OUT_DIR)), "voices": voices}
    (casting.OUT_DIR / "kandidaten.json").write_text(json.dumps(out, indent=2, ensure_ascii=False))
    return out


def settings_letters() -> str:
    try:
        return load_settings().get("stories", {}).get("casting", {}).get("letters") or "ABC"
    except Exception:  # noqa: BLE001
        return "ABC"


def send_to_telegram(result: dict) -> None:
    from src import telegram_sender as tg
    if not tg.enabled():
        print("Telegram ist nicht eingerichtet; alles liegt in assets/casting/.")
        return
    base = casting.OUT_DIR
    parts = ([] if result.get("finn_reused") else
             ["Finn der Fuchs: 4 Entwürfe, jeweils neben Little Bear"])
    letters = settings_letters()
    parts.append("Stimmen: pro Rolle 3 Hörproben mit echten Sätzen aus den Drehbüchern"
                 + (f" (neue Runde, Stimmen {letters[0]}–{letters[-1]})" if letters != "ABC" else ""))
    tg.send_message(
        "\U0001F3AC <b>Casting für Tiny Tune Bear Stories</b>\n\n"
        + "\n".join(f"{i}. {t}" for i, t in enumerate(parts, 1)) + "\n\n"
        "Kindlich klingende Stimmen gibt es bei ElevenLabs bewusst nicht. Little Bear "
        "und Finn bekommen deshalb helle, verspielte junge Stimmen, wie bei Zeichentrick-Sprechern.")
    if result.get("finn_preview") and not result.get("finn_reused"):
        tg.send_photo(base / result["finn_preview"], "<b>Finn:</b> Entwurf A, B, C oder D?")
        for letter, rel in result["finn"].items():
            tg.send_document(base / rel, f"Finn {letter}")
    if result.get("voices_error"):
        tg.send_message(
            "\u26A0\uFE0F <b>Stimmproben fehlen:</b> Der ElevenLabs-Schlüssel darf die "
            "Stimmenbibliothek noch nicht benutzen. Bei ElevenLabs unter API Keys beim "
            "Schlüssel die Rechte „Voices“ und „Text to Speech“ einschalten und "
            "„casting“ noch einmal starten. Finn wird dabei nicht neu gezeichnet.")
    for key, role in result.get("voices", {}).items():
        if not role["candidates"]:
            continue
        tg.send_message(f"\U0001F399 <b>{tg.esc(role['name'])}</b>\n<i>{tg.esc(role['line'])}</i>")
        for c in role["candidates"]:
            info = ", ".join(x for x in (c.get("accent"), c.get("age"), c.get("gender")) if x)
            note = " (Hörprobe des Sprechers, nicht unser Satz)" if c.get("source") == "preview" else ""
            tg.send_audio(base / c["file"],
                          f"{tg.esc(role['name'])} · <b>Stimme {c['letter']}</b>: "
                          f"{tg.esc(c.get('name') or '')} ({tg.esc(info)}){note}",
                          title=f"{role['name']} {c['letter']}", performer="Tiny Tune Bear Casting")
    if not any(r["candidates"] for r in result.get("voices", {}).values()):
        if not result.get("finn_reused"):
            tg.send_message("Schreib Claude im Chat, welcher Finn dir gefällt (A, B, C oder D).")
        print("Casting per Telegram geschickt (ohne Stimmen).")
        return
    example = " · ".join(f"{r['name'].split(' ')[0]} {r['candidates'][i % len(r['candidates'])]['letter']}"
                         for i, r in enumerate(result.get("voices", {}).values())
                         if r["candidates"])
    tg.send_message(
        "Fertig! Schreib Claude im Chat deine Wahl, zum Beispiel:\n\n"
        f"<code>{tg.esc(example)}</code>\n\n"
        "Passt bei einer Rolle keine Stimme, sag einfach, wie sie klingen soll.")
    print("Casting per Telegram geschickt.")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--only", choices=["finn", "voices"], help="nur einen Teil")
    ap.add_argument("--all", action="store_true",
                    help="alle Rollen neu casten (sonst nur Rollen ohne Stimme)")
    args = ap.parse_args()
    load_secrets_env()
    settings = load_settings()
    if args.demo:
        result = demo(settings)
    else:
        result = casting.run(settings, do_finn=args.only != "voices",
                             do_voices=args.only != "finn", all_roles=args.all)
    print(f"Fertig: {casting.OUT_DIR}")
    if not args.demo:
        try:
            send_to_telegram(result)
        except Exception as e:  # noqa: BLE001
            print(f"Telegram fehlgeschlagen: {e}")
    n = sum(len(r["candidates"]) for r in result.get("voices", {}).values())
    nothing_to_cast = not result.get("voices") and not result.get("voices_error")
    return 0 if (result.get("finn") or args.only == "voices") and \
        (n or args.only == "finn" or nothing_to_cast) else 1


if __name__ == "__main__":
    sys.exit(main())
