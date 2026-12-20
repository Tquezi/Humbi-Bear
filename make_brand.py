"""
make_brand.py
-------------
Einmalig: Profilbild- und Banner-Vorschlaege im Video-Stil erzeugen.
Start ueber GitHub: Actions -> Publish -> Run workflow -> Aufgabe
"brand-assets". Die Bilder landen in assets/brand/candidates/ (werden
gespeichert) und kommen per Telegram aufs Handy, falls eingerichtet.

  python make_brand.py           # echte Bilder (kostet wenige Cent)
  python make_brand.py --demo    # nur Aufbau testen, ohne Bild-API
"""

import argparse
import sys

from PIL import Image, ImageDraw

from src.brand_assets import hex_rgb
from src.brand_kit import (OUT_DIR, compose_banner, make_candidates,
                           preview_sheet)
from src.config import load_settings, resolve
from src.secrets_env import load_secrets_env


def demo(settings: dict) -> dict:
    """Ohne API: vorhandenes Baerenbild als Platzhalter verwenden."""
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    c = settings["brand"]["colors"]
    bear = Image.open(resolve(settings["brand"]["bear_avatar"])).convert("RGBA")
    profiles = []
    for k, col in enumerate([c["yellow"], c["sky"], c["mint"]], 1):
        img = Image.new("RGBA", (1024, 1024), hex_rgb(col) + (255,))
        b = bear.copy()
        b.thumbnail((760, 760))
        img.alpha_composite(b, ((1024 - b.width) // 2, (1024 - b.height) // 2))
        p = OUT_DIR / f"profil_{k}.png"
        img.convert("RGB").save(p)
        profiles.append(p)
    banners = []
    for k, (top, bottom) in enumerate([(c["yellow"], c["mint"]),
                                       (c["sky"], c["mint"])]):
        bg = Image.new("RGB", (1536, 1024), hex_rgb(top))
        ImageDraw.Draw(bg).ellipse([-300, 700, 1900, 1500],
                                   fill=hex_rgb(bottom))
        banners.append(compose_banner(bg, bear, settings,
                                      OUT_DIR / f"banner_{'AB'[k]}.jpg"))
    sheet = preview_sheet(profiles, banners, settings, OUT_DIR / "vorschau.jpg")
    return {"profiles": profiles, "banners": banners, "preview": sheet}


def send_to_telegram(result: dict) -> None:
    from src import telegram_sender as tg
    if not tg.enabled():
        print("Telegram ist nicht eingerichtet, Bilder liegen im Repo unter "
              "assets/brand/candidates/.")
        return
    tg.send_photo(result["preview"],
                  "<b>Neue Profilbild- und Banner-Vorschläge</b>\n"
                  "Profilbild 1, 2 oder 3? Banner A oder B?\n"
                  "Sag Claude im Chat, welche dir gefallen.")
    for p in result["profiles"] + result["banners"]:
        tg.send_document(p, tg.esc(p.name))
    print("Vorschlaege per Telegram geschickt.")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo", action="store_true")
    args = ap.parse_args()
    load_secrets_env()
    settings = load_settings()
    print("Erzeuge Profilbild- und Banner-Vorschlaege...")
    result = demo(settings) if args.demo else make_candidates(settings)
    print(f"Fertig: {OUT_DIR}")
    if not args.demo:
        try:
            send_to_telegram(result)
        except Exception as e:  # noqa: BLE001
            print(f"Telegram fehlgeschlagen: {e}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
