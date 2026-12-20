"""
image_generator.py
------------------
Erzeugt die Szenenbilder. Anbieter in settings.json -> images.provider:
  "gemini" (Standard seit 12/2026, src/gemini_image.py) oder "openai".

Gemini: Humbi-Vorlage (assets/brand/gemini/humbi_full.png) geht immer als
erstes Bild mit, dazu die Vorlage jeder anderen Figur, die im Szenentext
vorkommt (Papa, Mama, Finn, Dot ...). Ohne Vorlagen leidet der Stil.

Vorproduzierte Bilder: liegt assets/prepared/<song-id>/scene_XX_Y.png
(oder .jpg), wird es statt einer Neuerzeugung genommen.

OpenAI (alt):
Liegen Referenzbilder des Baeren in assets/brand (Profilbild, Banner),
wird der Endpunkt /images/edits mit diesen Bildern genutzt. So sieht der
Baer in jedem Video gleich aus. Ohne Referenzbilder wird nur mit der
Textbeschreibung aus settings.json gearbeitet.

Setup:
  IMAGE_API_KEY = OpenAI API-Key (Umgebungsvariable / GitHub Secret)
"""

import base64
import io
import os
import re
import time
from pathlib import Path

import requests
from PIL import Image

from . import gemini_image
from .config import resolve
from .songs import is_card

API_BASE = "https://api.openai.com/v1/images"


def _api_key() -> str:
    key = os.environ.get("IMAGE_API_KEY", "")
    if not key:
        raise RuntimeError("IMAGE_API_KEY ist nicht gesetzt.")
    return key


IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp")
MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
        ".webp": "image/webp"}


def reference_images(settings: dict) -> list[Path]:
    listed = [p for p in (resolve(x) for x in settings["images"]
                          .get("reference_images", [])) if p.exists()]
    if listed:
        return listed
    # Fallback: alle Bilder in assets/brand (egal wie sie heissen)
    brand_dir = resolve("assets/brand")
    found = sorted(p for p in brand_dir.glob("*")
                   if p.suffix.lower() in IMAGE_SUFFIXES)
    return found[:4]


def _prepare_reference(path: Path, settings: dict) -> bytes:
    """
    Referenzbild vorbereiten: durchsichtige Raender abschneiden, auf
    cremefarbenen Hintergrund legen (keine Transparenz, die als Maske
    missverstanden werden koennte) und auf max. 1024 px verkleinern
    (spart Kosten fuer Eingabebilder).
    """
    img = Image.open(path)
    if img.mode in ("RGBA", "LA") or "transparency" in img.info:
        img = img.convert("RGBA")
        bbox = img.getchannel("A").getbbox()
        if bbox:
            img = img.crop(bbox)
        cream = settings["brand"]["colors"]["cream"].lstrip("#")
        bg = Image.new("RGBA", img.size,
                       tuple(int(cream[i:i + 2], 16) for i in (0, 2, 4)) + (255,))
        bg.alpha_composite(img)
        img = bg
    img = img.convert("RGB")
    img.thumbnail((1024, 1024), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def build_prompt(scene: str, settings: dict, has_refs: bool) -> str:
    brand = settings["brand"]
    who = ("The main character is the bear from the reference image(s). "
           "Keep his face, fur colour, proportions and headphones exactly "
           f"the same ({brand['mascot']})."
           if has_refs else f"The main character is {brand['mascot']}.")
    return (
        f"{scene.strip()} "
        f"{who} "
        f"Style: {brand['style']}. "
        "Wide 16:9 landscape composition. Keep the main action in the upper "
        "two thirds; the bottom quarter is calm and simple (lyrics appear "
        "there). Child-friendly and safe for toddlers, nothing scary. "
        "No text, no letters, no numbers, no logos, no watermark."
    )


def _request(prompt: str, settings: dict, refs: list[Path]) -> bytes:
    cfg = settings["images"]
    headers = {"Authorization": f"Bearer {_api_key()}"}
    if refs:
        files = [("image[]", (f"ref_{i}.png", _prepare_reference(p, settings),
                              "image/png"))
                 for i, p in enumerate(refs)]
        data = {"model": cfg["model"], "prompt": prompt,
                "size": cfg["size"], "quality": cfg["quality"], "n": "1"}
        resp = requests.post(f"{API_BASE}/edits", headers=headers,
                             files=files, data=data, timeout=300)
    else:
        resp = requests.post(
            f"{API_BASE}/generations", headers=headers,
            json={"model": cfg["model"], "prompt": prompt,
                  "size": cfg["size"], "quality": cfg["quality"], "n": 1},
            timeout=300)
    if resp.status_code != 200:
        raise RuntimeError(f"Bildgenerierung fehlgeschlagen "
                           f"({resp.status_code}): {resp.text[:300]}")
    return base64.b64decode(resp.json()["data"][0]["b64_json"])


# --------------------------------------------------------------------------
# Gemini
# --------------------------------------------------------------------------

# Stichwort im Szenentext -> Figur (Datei <figur>_full.png in gemini_refs_dir)
GEMINI_CHARACTERS = {
    r"papa": "papa_bear", r"mama": "mama_bear", r"finn": "finn",
    r"fox": "finn", r"(?<!polka )dot": "dot",
    r"(?<!rubber )(?<!toy )duck": "dot", r"milo": "milo", r"pip": "pip",
    r"hazel": "hazel", r"tilly": "tilly", r"owl": "grandpa_owl",
    r"benny": "benny", r"badger": "doctor_badger",
}

GEMINI_MASCOT = (
    "a cute round cartoon bear cub with warm light-brown fur, a big round "
    "peach-beige face, small round dark-brown eyes with tiny white "
    "highlights, a dark-brown nose, rosy pink cheeks and a gentle smile, "
    "round ears with peach inner ears, wearing dark grey over-ear "
    "headphones, with a chubby little body and a peach-beige tummy")
GEMINI_STYLE = (
    "soft 2D children's book illustration exactly like the attached bear "
    "(clean brown outlines, soft shading), bright cozy and safe mood, soft "
    "pastel palette led by pastel yellow with cream, mint, sky blue and "
    "peach")
# Flash-Fix: ohne diese Saetze malt gemini-3.1-flash-image unten gern einen
# leeren Streifen mit erfundenem Text (Untertitel-Platz missverstanden).
GEMINI_EDGE = (
    "The illustration fills the whole frame edge to edge: no white or empty "
    "band, no caption box, no border, no frame.")
GEMINI_FRAME = (
    "Wide 16:9 landscape composition. Keep the characters and main action in "
    "the upper two thirds; the bottom quarter shows only calm, simple parts "
    "of the same scene (floor, grass, rug or table top) that continue right "
    f"to the bottom edge. {GEMINI_EDGE}")
GEMINI_SAFE = (
    "Child-friendly and safe for toddlers, nothing scary. Absolutely no text "
    "anywhere in the picture: no words, no letters, no captions, no numbers, "
    "no logos, no watermark.")


def provider(settings: dict) -> str:
    return str(settings["images"].get("provider", "openai")).lower()


def _gemini_dir(settings: dict) -> Path:
    return resolve(settings["images"].get("gemini_refs_dir",
                                          "assets/brand/gemini"))


def gemini_characters(scene: str) -> list[str]:
    """Figuren (ausser Humbi), die im Szenentext vorkommen, in fester
    Reihenfolge und ohne Doppelte."""
    low = scene.lower()
    found: list[str] = []
    for word, fig in GEMINI_CHARACTERS.items():
        if fig not in found and re.search(rf"\b{word}\b", low):
            found.append(fig)
    return found


def gemini_refs(scene: str, settings: dict) -> tuple[list[Path], list[str]]:
    """[humbi_full.png, weitere Figuren...], [Figurennamen]. Fehlt die
    Humbi-Vorlage, bricht der Lauf ab (ohne Vorlage stimmt der Stil nicht)."""
    d = _gemini_dir(settings)
    humbi = d / "humbi_full.png"
    if not humbi.exists():
        raise RuntimeError(f"Gemini-Vorlage fehlt: {humbi}")
    refs, names = [humbi], []
    for fig in gemini_characters(scene):
        p = d / f"{fig}_full.png"
        if p.exists():
            refs.append(p)
            names.append(fig)
    return refs, names


def build_gemini_prompt(scene: str, others: list[str]) -> str:
    """Wie werkzeuge/gemini_app_szenen.ps1 (Gemini-App-Bilder)."""
    extra = ""
    if others:
        extra = (" The other characters (" + ", ".join(others) + ") look "
                 "exactly like their attached reference images, in the same "
                 "style.")
    return (
        f"Create an image. {scene.strip()}{extra} The main character is the "
        "little bear cub with headphones from the first attached reference "
        "image. Keep his face, fur colour, proportions and headphones "
        f"exactly the same ({GEMINI_MASCOT}). Style: {GEMINI_STYLE}. "
        f"{GEMINI_FRAME} {GEMINI_SAFE}")


def generate_gemini_scene(scene: str, settings: dict, out_path: Path) -> Path:
    refs, names = gemini_refs(scene, settings)
    raw = gemini_image.generate(build_gemini_prompt(scene, names), refs,
                                settings["images"].get("model"), "16:9")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    Image.open(io.BytesIO(raw)).convert("RGB").save(out_path, "PNG")
    return out_path


# --------------------------------------------------------------------------
# Vorproduzierte Bilder (z. B. aus der Gemini-App)
# --------------------------------------------------------------------------

def prepared_dir(song_id: str, settings: dict) -> Path:
    base = settings["images"].get("prepared_dir", "assets/prepared")
    return resolve(base) / song_id


def prepared_image(song_id: str, name: str, settings: dict) -> Path | None:
    d = prepared_dir(song_id, settings)
    for suffix in IMAGE_SUFFIXES:
        p = d / f"{name}{suffix}"
        if p.exists():
            return p
    return None


def has_prepared(song_id: str, settings: dict) -> bool:
    d = prepared_dir(song_id, settings)
    return d.is_dir() and any(d.glob("scene_*"))


# --------------------------------------------------------------------------
# OpenAI (alt)
# --------------------------------------------------------------------------

def generate_image(prompt: str, settings: dict, refs: list[Path],
                   out_path: Path, retries: int = 2) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(retries + 1):
        try:
            out_path.write_bytes(_request(prompt, settings, refs))
            return out_path
        except (RuntimeError, requests.RequestException) as e:
            if attempt == retries:
                raise
            print(f"  Bild-Versuch {attempt + 1} fehlgeschlagen: {e}")
            time.sleep(5 * (attempt + 1))
    return out_path


def generate_scene_images(song: dict, settings: dict,
                          out_dir: Path) -> dict[int, list[Path]]:
    """
    Ein Bild pro gesungenem Abschnitt (zwei bei 'scenes' mit 2 Eintraegen).
    Gibt {abschnitts_index: [bildpfade]} zurueck. Vorhandene Bilder werden
    wiederverwendet (spart Kosten bei einem erneuten Lauf).
    """
    use_gemini = provider(settings) == "gemini"
    refs = [] if use_gemini else reference_images(settings)
    if not use_gemini and not refs:
        print("  Hinweis: keine Referenzbilder in assets/brand gefunden, "
              "nutze nur die Textbeschreibung des Baeren.")
    if has_prepared(song["id"], settings):
        print(f"  Vorproduzierte Bilder: "
              f"{prepared_dir(song['id'], settings)}")
    result: dict[int, list[Path]] = {}
    cache: dict[str, Path] = {}
    for i, section in enumerate(song["sections"]):
        if is_card(section) or not section.get("lines"):
            continue
        scenes = section.get("scenes") or [section["scene"]]
        paths = []
        for j, scene in enumerate(scenes):
            # Wiederholte Refrains mit gleicher Szene nur einmal erzeugen
            key = scene.strip().lower()
            if key in cache:
                paths.append(cache[key])
                continue
            name = f"scene_{i:02d}_{j}"
            path = out_dir / f"{name}.png"
            ready = prepared_image(song["id"], name, settings)
            if ready is not None:
                path = ready
            elif not path.exists():
                print(f"  Bild {i:02d}.{j}: {scene[:60]}...")
                if use_gemini:
                    generate_gemini_scene(scene, settings, path)
                else:
                    generate_image(build_prompt(scene, settings, bool(refs)),
                                   settings, refs, path)
            cache[key] = path
            paths.append(path)
        result[i] = paths
    return result
