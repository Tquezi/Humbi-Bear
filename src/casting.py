"""
casting.py
----------
Vorschläge zum Aussuchen für die Geschichten-Serie:

  1. Finn der Fuchs: 4 Design-Entwürfe im selben Zeichenstil wie Little Bear
     (gleiches Bildmodell, Little Bear als Stilvorlage), dazu eine Übersicht,
     auf der jeder Entwurf neben Little Bear steht.
  2. Stimmen: pro Rolle 3 Stimmen aus der ElevenLabs-Stimmenbibliothek. Jede
     Stimme spricht eine echte Zeile aus den Drehbüchern.

Hinweis: Die ElevenLabs-Bibliothek enthält bewusst keine kindlich klingenden
Stimmen. Little Bear und Finn bekommen deshalb helle, verspielte junge
Stimmen, wie bei Zeichentrick-Sprechern üblich.

Ergebnis in assets/casting/:
  finn_A.png .. finn_D.png, finn_vorschau.jpg
  stimmen/<rolle>_<A|B|C>.mp3   (2. Runde: D|E|F usw.)
  kandidaten.json   (Stimmen-IDs, damit die Auswahl danach übernommen wird;
                     neue Runden werden angehängt, alte Vorschläge bleiben)

Neue Runde nur für einzelne Rollen: in settings.json unter stories.casting
"roles" (z. B. ["dot", "hazel", "milo"]) und "letters" (z. B. "DEF") setzen.
Schon vorgeschlagene Stimmen werden dann nicht noch einmal angeboten.
"""

import json
import os
import time
from pathlib import Path

import requests
from PIL import Image, ImageDraw

from .brand_assets import font, hex_rgb
from .brand_kit import _has_transparency, _remove_plain_background, _request, _style
from .config import resolve

OUT_DIR = resolve("assets/casting")
EL_API = "https://api.elevenlabs.io/v1"

# --------------------------------------------------------------------------
# Finn
# --------------------------------------------------------------------------

FINN_VARIANTS = {
    "A": "a small fox cub with bright orange-red fur, a cream-white chest and "
         "muzzle, a white tail tip and pointy ears with dark tips, wearing a "
         "cozy green knitted scarf",
    "B": "a small fox cub with soft ginger-orange fur, extra fluffy cheeks, big "
         "ears and a white tail tip, wearing a dark forest-green scarf with one "
         "thin cream stripe",
    "C": "a slim, quick-looking little fox cub with red-orange fur, a cheeky but "
         "friendly grin and a big bushy tail with a white tip, wearing a bright "
         "mint-green scarf",
    "D": "a round, chubby little fox cub about the same size as the bear, warm "
         "orange fur, dark-brown paws and lower legs, a white tail tip, wearing "
         "a long green scarf with the ends fluttering",
}


def _finn_prompt(variant: str, settings: dict) -> str:
    return (
        "Character design for a NEW character in the same children's series as "
        "the bear in the reference image. Draw the new character in exactly the "
        "same art style as that bear: the same flat 2D children's-book look, "
        "soft shading, rounded shapes, small round dark eyes with tiny white "
        "highlights, rosy cheeks, a big head and a small chubby body. Do NOT "
        f"draw the bear. The new character is {variant}. Full body, standing "
        "and facing the viewer with a friendly smile, the whole body visible "
        f"from ears to feet. {_style(settings)}")


def make_finn(settings: dict) -> dict:
    ref = resolve("assets/brand/bear_full.png")
    refs = [ref] if ref.exists() else []
    paths = {}
    for letter, variant in FINN_VARIANTS.items():
        print(f"  Finn {letter}...")
        prompt = _finn_prompt(variant, settings)
        try:
            img = _request(prompt + " Isolated on a transparent background, no "
                           "ground, no shadow.", settings, "1024x1536", refs,
                           background="transparent")
        except RuntimeError as e:
            print(f"  Transparenz nicht möglich ({e}), stelle selbst frei...")
            img = None
        if img is None or not _has_transparency(img):
            img = _request(prompt + " Isolated on a plain pure white background, "
                           "no ground, no shadow.", settings, "1024x1536", refs)
            img = _remove_plain_background(img)
        p = OUT_DIR / f"finn_{letter}.png"
        img.save(p)
        paths[letter] = p
    return paths


def _fit(img: Image.Image, h: int) -> Image.Image:
    bbox = img.getchannel("A").getbbox()
    img = img.crop(bbox) if bbox else img
    return img.resize((round(img.width * h / img.height), h), Image.LANCZOS)


def finn_preview(paths: dict, settings: dict) -> Path:
    """2x2-Übersicht: jeder Entwurf neben Little Bear."""
    c = settings["brand"]["colors"]
    bear = Image.open(resolve("assets/brand/bear_full.png")).convert("RGBA")
    pw, ph = 900, 760
    sheet = Image.new("RGB", (pw * 2, ph * 2 + 110), hex_rgb(c["cream"]))
    d = ImageDraw.Draw(sheet)
    d.text((40, 30), "Finn der Fuchs: Entwurf A, B, C oder D?",
           font=font(settings, 54), fill=hex_rgb(c["dark_brown"]))
    bg_cols = [c["mint"], c["sky"], c["peach"], c["yellow"]]
    for k, (letter, p) in enumerate(paths.items()):
        x0, y0 = (k % 2) * pw, 110 + (k // 2) * ph
        panel = Image.new("RGBA", (pw - 30, ph - 30), hex_rgb(bg_cols[k]) + (255,))
        b = _fit(bear, 470)
        f = _fit(Image.open(p).convert("RGBA"), 470)
        gap = 40
        total = b.width + gap + f.width
        bx = (panel.width - total) // 2
        base = panel.height - 60
        panel.alpha_composite(b, (bx, base - b.height))
        panel.alpha_composite(f, (bx + b.width + gap, base - f.height))
        sheet.paste(panel.convert("RGB"), (x0 + 15, y0 + 15))
        d.text((x0 + 45, y0 + 35), letter, font=font(settings, 90),
               fill=hex_rgb(c["dark_brown"]), stroke_width=6, stroke_fill="white")
    out = OUT_DIR / "finn_vorschau.jpg"
    sheet.save(out, "JPEG", quality=90)
    return out


# --------------------------------------------------------------------------
# Stimmen
# --------------------------------------------------------------------------

ROLES = [
    {"key": "narrator", "name": "Erzähler",
     "line": "Welcome to Honey Hollow. It's a small, sunny valley with a meadow, "
             "a stream, a pond, and a big old oak tree right in the middle. In a "
             "round hut at the edge of the meadow lives Little Bear.",
     "flavors": [
         {"gender": "female", "age": "middle_aged", "use_cases": ["narrative_story"], "descriptives": ["calm"]},
         {"gender": "male", "age": "middle_aged", "use_cases": ["narrative_story"], "descriptives": ["warm"]},
         {"gender": "female", "age": "young", "use_cases": ["narrative_story"], "descriptives": ["soft"]},
     ]},
    {"key": "little_bear", "name": "Little Bear",
     "line": "Look at that! A whole basket. Tune-tastic! ... I wonder where the "
             "fox is sleeping tonight. I wonder if he's all alone.",
     "flavors": [
         {"gender": "male", "age": "young", "use_cases": ["characters_animation"], "descriptives": ["playful"], "search": "cartoon"},
         {"gender": "female", "age": "young", "use_cases": ["characters_animation"], "descriptives": ["soft"]},
         {"gender": "male", "age": "young", "use_cases": ["conversational"], "descriptives": ["upbeat"]},
     ]},
    {"key": "finn", "name": "Finn der Fuchs",
     "line": "I'm Finn. I just moved here, from a forest far, far away. ... I "
             "thought you were a berry thief!",
     "flavors": [
         {"gender": "male", "age": "young", "use_cases": ["characters_animation"], "descriptives": ["upbeat"]},
         {"gender": "male", "age": "young", "use_cases": ["characters_animation"], "descriptives": ["confident"]},
         {"gender": "female", "age": "young", "use_cases": ["characters_animation"], "descriptives": ["playful"]},
     ]},
    {"key": "mama_bear", "name": "Mama Bear",
     "line": "That's okay, Little Bear. Meeting someone new can feel a little "
             "scary. It feels scary for everyone sometimes.",
     "flavors": [
         {"gender": "female", "age": "middle_aged", "use_cases": ["conversational"], "descriptives": ["warm"]},
         {"gender": "female", "age": "middle_aged", "use_cases": ["narrative_story"], "descriptives": ["soft"]},
         {"gender": "female", "age": "young", "use_cases": ["conversational"], "descriptives": ["calm"]},
     ]},
    {"key": "papa_bear", "name": "Papa Bear",
     "line": "And this time, go slowly. Slow is friendly. ... Sleep well, Little "
             "Bear. Things often look brighter in the morning.",
     "flavors": [
         {"gender": "male", "age": "middle_aged", "use_cases": ["conversational"], "descriptives": ["deep"]},
         {"gender": "male", "age": "middle_aged", "use_cases": ["narrative_story"], "descriptives": ["warm"]},
         {"gender": "male", "age": "old", "use_cases": ["conversational"], "descriptives": ["calm"]},
     ]},
    {"key": "grandpa_owl", "name": "Grandpa Owl",
     "line": "Hoo-hoo! Who is rustling my branches? ... Helping each other... "
             "that's how friendships grow.",
     "flavors": [
         {"gender": "male", "age": "old", "use_cases": ["narrative_story"], "descriptives": ["deep"]},
         {"gender": "male", "age": "old", "use_cases": ["characters_animation"]},
         {"gender": "male", "age": "old", "use_cases": ["narrative_story"], "descriptives": ["calm"], "search": "grandpa"},
     ]},
    {"key": "dot", "name": "Dot die Ente",
     "line": "Oh, hello, hello! I'm Dot! Do you like puddles? I love puddles! "
             "Big ones, small ones, muddy ones, sparkly ones!",
     # 2. Runde (15.10.): Owner wünscht sich eine höhere Stimme
     "flavors": [
         {"gender": "female", "age": "young", "use_cases": ["characters_animation"], "descriptives": ["cute"], "search": "high-pitched"},
         {"gender": "female", "age": "young", "use_cases": ["characters_animation"], "search": "squeaky"},
         {"gender": "female", "age": "young", "use_cases": ["characters_animation"], "descriptives": ["cute"], "search": "cartoon"},
     ]},
    {"key": "hazel", "name": "Hazel die Igelin",
     "line": "Gently. Seeds like a soft blanket of earth. Not too heavy. ... "
             "There. Cozy and warm. ... My name is Hazel. Hello, Little Bear.",
     # 2. Runde (15.10.): Owner wünscht sich eine ruhigere Stimme
     "flavors": [
         {"gender": "female", "age": "young", "use_cases": ["characters_animation"], "descriptives": ["gentle"]},
         {"gender": "female", "age": "young", "use_cases": ["narrative_story"], "descriptives": ["calm"], "search": "soothing"},
         {"gender": "female", "age": "young", "use_cases": ["conversational"], "descriptives": ["soft"], "search": "calm"},
     ]},
    {"key": "pip", "name": "Pip die Häsin",
     "line": "I... I know a way across. There's a shallow place. Follow me... "
             "very quietly.",
     "flavors": [
         {"gender": "female", "age": "young", "use_cases": ["characters_animation"], "descriptives": ["soft"]},
         {"gender": "female", "age": "young", "use_cases": ["narrative_story"], "descriptives": ["soft"], "search": "gentle"},
         {"gender": "female", "age": "young", "use_cases": ["conversational"], "descriptives": ["calm"]},
     ]},
    {"key": "tilly", "name": "Tilly die Schildkröte",
     "line": "Hello there... no need to hurry. ... I saw something green this "
             "morning. It's hanging on a branch... right over the water.",
     "flavors": [
         {"gender": "female", "age": "old", "use_cases": ["narrative_story"], "descriptives": ["calm"]},
         {"gender": "female", "age": "middle_aged", "use_cases": ["characters_animation"], "descriptives": ["calm"]},
         {"gender": "female", "age": "old", "use_cases": ["characters_animation"], "search": "grandma"},
     ]},
    {"key": "milo", "name": "Milo die Maus",
     "line": "Hello! I'm Milo! I'm a mouse! I came in the winter! ... Seed "
             "number twenty-one... twenty-two... I'm losing count!",
     # 2. Runde (15.10.): Owner wünscht sich Milo aufgedrehter, verrückter
     "flavors": [
         {"gender": "male", "age": "young", "use_cases": ["characters_animation"], "search": "energetic"},
         {"gender": "male", "age": "young", "use_cases": ["characters_animation"], "search": "squeaky"},
         {"gender": "male", "age": "young", "use_cases": ["characters_animation"], "search": "quirky"},
     ]},
    {"key": "doctor_badger", "name": "Doctor Badger",
     "line": "Hello there, little ones. It's very late to be out in the snow. "
             "Come along... my lantern will show us the way home.",
     "flavors": [
         {"gender": "male", "age": "middle_aged", "use_cases": ["narrative_story"], "descriptives": ["calm"]},
         {"gender": "male", "age": "old", "use_cases": ["conversational"], "descriptives": ["warm"]},
         {"gender": "male", "age": "middle_aged", "use_cases": ["conversational"], "descriptives": ["deep"]},
     ]},
    {"key": "benny", "name": "Benny der Biber",
     "line": "Hello there! I'm Benny. I build things. ... First we draw a "
             "plan, then we build it, all together. One branch at a time!",
     "flavors": [
         {"gender": "male", "age": "young", "use_cases": ["characters_animation"], "descriptives": ["deep"]},
         {"gender": "male", "age": "young", "use_cases": ["conversational"], "descriptives": ["calm"]},
         {"gender": "male", "age": "middle_aged", "use_cases": ["characters_animation"], "descriptives": ["warm"]},
     ]},
]


def roles_to_cast(settings: dict, all_roles: bool = False) -> list[dict]:
    """Nur Rollen ohne Stimme in settings.json (neue Figuren), damit
    bestehende Stimmen nicht noch einmal Geld kosten."""
    if all_roles:
        return list(ROLES)
    have = set(settings.get("stories", {}).get("voices", {}))
    only = settings.get("stories", {}).get("casting", {}).get("roles")
    return [r for r in ROLES if r["key"] not in have
            and (not only or r["key"] in only)]


def _previous() -> dict:
    """Vorschläge früherer Runden (assets/casting/kandidaten.json)."""
    p = OUT_DIR / "kandidaten.json"
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except ValueError:
            pass
    return {}


def _el_key() -> str:
    key = os.environ.get("ELEVENLABS_API_KEY", "")
    if not key:
        raise RuntimeError("ELEVENLABS_API_KEY ist nicht gesetzt.")
    return key


class VoiceAccessError(RuntimeError):
    """Der ElevenLabs-Schlüssel darf die Stimmenbibliothek nicht nutzen."""


def _search(params: dict) -> list[dict]:
    # keine Stimmen mit Aufpreis pro Zeichen
    q = {"page_size": 30, "language": "en", "sort": "cloned_by_count",
         "include_custom_rates": "false"}
    q.update(params)          # Listen werden als wiederholte Parameter gesendet
    resp = requests.get(f"{EL_API}/shared-voices", params=q,
                        headers={"xi-api-key": _el_key()}, timeout=60)
    if resp.status_code in (401, 403):
        # z. B. "missing_permissions": dem Schlüssel fehlt das Recht "Voices"
        raise VoiceAccessError(f"{resp.status_code}: {resp.text[:300]}")
    if resp.status_code != 200:
        print(f"    Suche {q} → {resp.status_code}: {resp.text[:200]}")
        return []
    return resp.json().get("voices", [])


def find_voice(flavor: dict, used: set) -> dict | None:
    """Sucht passende Stimmen; lockert die Filter schrittweise."""
    params = dict(flavor)
    for drop in [None, "search", "descriptives", "use_cases", "age"]:
        if drop:
            params.pop(drop, None)
        for v in _search(params):
            if v["voice_id"] in used:
                continue
            text = " ".join(str(v.get(k, "")) for k in ("name", "description", "descriptive")).lower()
            if any(w in text for w in ("childlike", "child-like", "child voice",
                                       "kid voice", "little girl", "little boy",
                                       "baby voice")):
                continue
            # Stimmen, die nicht zu einer Kinderserie passen
            if any(w in text for w in ("sensual", "seductive", "sexy", "intimate",
                                       "malevolent", "villain", "evil", "sinister",
                                       "horror", "creepy", "scary", "robotic",
                                       "asmr", "erotic", "dark")):
                continue
            used.add(v["voice_id"])
            return v
    return None


def _tts(voice: dict, text: str, model: str, out: Path,
         vs: dict | None = None) -> str:
    headers = {"xi-api-key": _el_key(), "Content-Type": "application/json"}
    body = {"text": text, "model_id": model,
            "voice_settings": vs or {"stability": 0.5, "similarity_boost": 0.75,
                                     "style": 0.3, "use_speaker_boost": True}}
    url = f"{EL_API}/text-to-speech/{voice['voice_id']}?output_format=mp3_44100_128"
    resp = requests.post(url, headers=headers, json=body, timeout=120)
    if resp.status_code in (400, 422) and "speed" in body["voice_settings"] \
            and "speed" in resp.text.lower():
        body["voice_settings"] = {k: v for k, v in body["voice_settings"].items()
                                  if k != "speed"}
        resp = requests.post(url, headers=headers, json=body, timeout=120)
    if resp.status_code != 200 and voice.get("public_owner_id"):
        # Manche Bibliotheksstimmen müssen erst gespeichert werden
        requests.post(f"{EL_API}/voices/add/{voice['public_owner_id']}/{voice['voice_id']}",
                      headers=headers, json={"new_name": f"TTB {voice.get('name', '')}"[:40]},
                      timeout=60)
        time.sleep(2)
        resp = requests.post(url, headers=headers, json=body, timeout=120)
    if resp.status_code == 200:
        out.write_bytes(resp.content)
        return "tts"
    # Notlösung: Hörprobe des Sprechers
    if voice.get("preview_url"):
        r = requests.get(voice["preview_url"], timeout=60)
        if r.status_code == 200:
            out.write_bytes(r.content)
            return "preview"
    raise RuntimeError(f"Stimme {voice.get('name')}: {resp.status_code} {resp.text[:200]}")


def make_voices(settings: dict, all_roles: bool = False) -> dict:
    model = settings.get("stories", {}).get("tts_model", "eleven_multilingual_v2")
    vdir = OUT_DIR / "stimmen"
    vdir.mkdir(parents=True, exist_ok=True)
    roles = roles_to_cast(settings, all_roles)
    if not roles:
        print("  Alle Rollen haben schon eine Stimme.")
        return {}
    st = settings.get("stories", {})
    letters = st.get("casting", {}).get("letters") or "ABC"
    # schon vergebene und schon vorgeschlagene Stimmen nicht noch einmal
    used = set(st.get("voices", {}).values())
    for r in _previous().get("voices", {}).values():
        used.update(c["voice_id"] for c in r.get("candidates", []))
    from .story_voice import voice_settings
    result = {}
    for role in roles:
        print(f"  Stimmen für {role['name']}...")
        vs = voice_settings(role["key"], st)
        entries = []
        for letter, flavor in zip(letters, role["flavors"]):
            v = find_voice(flavor, used)
            if not v:
                print(f"    {letter}: keine passende Stimme gefunden")
                continue
            p = vdir / f"{role['key']}_{letter}.mp3"
            try:
                source = _tts(v, role["line"], model, p, vs)
            except Exception as e:  # noqa: BLE001
                print(f"    {letter}: {e}")
                continue
            entries.append({
                "letter": letter, "voice_id": v["voice_id"],
                "public_owner_id": v.get("public_owner_id"),
                "name": v.get("name"), "gender": v.get("gender"),
                "age": v.get("age"), "accent": v.get("accent"),
                "descriptive": v.get("descriptive"),
                "use_case": v.get("use_case"), "file": str(p.relative_to(OUT_DIR)),
                "source": source})
            print(f"    {letter}: {v.get('name')} ({v.get('accent')}, {v.get('age')}) [{source}]")
        result[role["key"]] = {"name": role["name"], "line": role["line"],
                               "candidates": entries}
    return result


# --------------------------------------------------------------------------

def run(settings: dict, do_finn: bool = True, do_voices: bool = True,
        all_roles: bool = False) -> dict:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = {"finn": {}, "voices": {}}
    existing = {k: OUT_DIR / f"finn_{k}.png" for k in FINN_VARIANTS}
    if do_finn and all(p.exists() for p in existing.values()):
        # Entwürfe gibt es schon (vorheriger Lauf): nicht neu erzeugen,
        # damit die Auswahl gleich bleibt und nichts doppelt kostet
        print("Finn-Entwürfe gibt es schon, werden nicht neu erzeugt.")
        out["finn"] = {k: str(v.relative_to(OUT_DIR)) for k, v in existing.items()}
        out["finn_preview"] = "finn_vorschau.jpg"
        out["finn_reused"] = True
    elif do_finn:
        print("Finn-Entwürfe...")
        paths = make_finn(settings)
        out["finn"] = {k: str(v.relative_to(OUT_DIR)) for k, v in paths.items()}
        out["finn_preview"] = str(finn_preview(paths, settings).relative_to(OUT_DIR))
    if do_voices:
        print("Stimmproben...")
        try:
            out["voices"] = make_voices(settings, all_roles)
        except VoiceAccessError as e:
            print(f"  Stimmenbibliothek nicht erlaubt: {e}")
            out["voices_error"] = str(e)
    # frühere Runden behalten, neue Vorschläge anhängen
    merged = _previous()
    merged.update({k: v for k, v in out.items() if k != "voices" and v})
    mv = merged.setdefault("voices", {})
    for key, role in out.get("voices", {}).items():
        if key in mv:
            mv[key]["line"] = role["line"]
            mv[key]["candidates"] = [c for c in mv[key].get("candidates", [])
                                     if c["letter"] not in
                                     {n["letter"] for n in role["candidates"]}] \
                + role["candidates"]
        else:
            mv[key] = role
    (OUT_DIR / "kandidaten.json").write_text(
        json.dumps(merged, indent=2, ensure_ascii=False), encoding="utf-8")
    return out
