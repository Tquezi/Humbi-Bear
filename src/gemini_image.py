"""
gemini_image.py
---------------
Bilder ueber die Gemini API (Google AI Studio) erzeugen.

POST https://generativelanguage.googleapis.com/v1beta/models/<model>:generateContent
Header x-goog-api-key = GEMINI_API_KEY (GitHub Secret). Lokal geht auch die
Datei %USERPROFILE%/.tiny-tune-bear/gemini-key.txt.

Teile der Anfrage: zuerst der Text, danach die Referenzbilder (PNG).
Antwort: candidates[0].content.parts[].inlineData.data (base64-PNG).
Gemini liefert bei 16:9 etwa 1376x768; das Video skaliert passend
(video_assembler._cover).
"""

import base64
import io
import json
import os
import time
from pathlib import Path

import requests
from PIL import Image

API_URL = ("https://generativelanguage.googleapis.com/v1beta/models/"
           "{model}:generateContent")
DEFAULT_MODEL = "gemini-3.1-flash-image"
RETRY_STATUS = (429, 500, 502, 503, 504)


class GeminiError(RuntimeError):
    """Bild konnte nicht erzeugt werden."""


class GeminiRejected(GeminiError):
    """Anfrage abgelehnt (400 / Sicherheitsfilter / kein Bild)."""


class GeminiFatal(GeminiError):
    """Schluessel fehlt oder ungueltig, Modell unbekannt: nicht wiederholen."""


def api_key() -> str:
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        local = Path.home() / ".tiny-tune-bear" / "gemini-key.txt"
        if local.exists():
            key = local.read_text(encoding="utf-8").strip()
    if not key:
        raise GeminiFatal("GEMINI_API_KEY ist nicht gesetzt (GitHub Secret "
                          "GEMINI_API_KEY bzw. ~/.tiny-tune-bear/"
                          "gemini-key.txt).")
    return key


def aspect_for_size(size: str | None, default: str = "16:9") -> str:
    """'1536x1024' -> '16:9' (Querformat, Video ist 16:9), '1024x1536' ->
    '2:3', '1024x1024' -> '1:1'."""
    try:
        w, h = (int(x) for x in str(size).lower().split("x"))
    except (ValueError, TypeError):
        return default
    if w > h:
        return "16:9"
    if h > w:
        return "2:3"
    return "1:1"


def _ref_png(path: Path, max_side: int = 1024) -> bytes:
    """Referenz als PNG (max. 1024 px). Transparenz bleibt erhalten."""
    img = Image.open(path)
    img = img.convert("RGBA") if img.mode in ("RGBA", "LA", "P") else \
        img.convert("RGB")
    img.thumbnail((max_side, max_side), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def generate(prompt: str, refs: list[Path] | None = None,
             model: str | None = None, aspect: str = "16:9",
             attempts: int = 5) -> bytes:
    """Erzeugt ein Bild und gibt die Bilddaten (PNG) zurueck.
    Wiederholt bei 429/5xx und Netzwerkfehlern mit wachsender Pause."""
    model = model or DEFAULT_MODEL
    parts: list[dict] = [{"text": prompt}]
    for p in refs or []:
        parts.append({"inline_data": {
            "mime_type": "image/png",
            "data": base64.b64encode(_ref_png(Path(p))).decode()}})
    body = {"contents": [{"parts": parts}],
            "generationConfig": {"responseModalities": ["IMAGE"],
                                 "imageConfig": {"aspectRatio": aspect}}}
    headers = {"x-goog-api-key": api_key(),
               "Content-Type": "application/json"}
    url = API_URL.format(model=model)
    last = ""
    for attempt in range(attempts):
        try:
            resp = requests.post(url, headers=headers, json=body, timeout=300)
        except requests.RequestException as e:
            last = f"Netzwerkfehler: {e}"
            wait = 10 * (attempt + 1)
            print(f"  Gemini: {last}, neuer Versuch in {wait} s...")
            time.sleep(wait)
            continue
        if resp.status_code == 200:
            data = resp.json()
            cands = data.get("candidates") or []
            for part in (cands[0].get("content", {}).get("parts", [])
                         if cands else []):
                inline = part.get("inlineData") or part.get("inline_data")
                if inline and inline.get("data"):
                    return base64.b64decode(inline["data"])
            reason = (cands[0].get("finishReason") if cands else None) or \
                (data.get("promptFeedback") or {}).get("blockReason") or \
                "keine Bilddaten"
            # Kein Bild (z. B. Sicherheitsfilter, IMAGE_OTHER): einmal
            # wiederholen lohnt sich oft, danach als Ablehnung melden.
            last = f"kein Bild in der Antwort ({reason})"
            if attempt >= 1:
                raise GeminiRejected(f"Gemini ({model}): {last}")
            print(f"  Gemini: {last}, neuer Versuch...")
            time.sleep(3)
            continue
        text = resp.text[:400]
        last = f"{resp.status_code}: {text}"
        if resp.status_code in (401, 403):
            raise GeminiFatal(f"Gemini: Schluessel ungueltig oder kein "
                              f"Zugriff ({last}).")
        if resp.status_code == 404:
            raise GeminiFatal(f"Gemini: Modell '{model}' unbekannt ({last}).")
        if resp.status_code in RETRY_STATUS:
            wait = 20 * (attempt + 1)
            print(f"  Gemini {resp.status_code} (ueberlastet/Limit), "
                  f"neuer Versuch in {wait} s...")
            time.sleep(wait)
            continue
        raise GeminiRejected(f"Gemini ({model}) lehnt ab: {last}")
    hint = (" Tages-Kontingent oder Guthaben erschoepft? (aistudio.google."
            "com -> Billing)" if last.startswith("429") else "")
    raise GeminiError(f"Gemini ({model}): nach {attempts} Versuchen kein "
                      f"Bild ({last}).{hint}")


def generate_image(prompt: str, refs: list[Path] | None = None,
                   model: str | None = None, aspect: str = "16:9"
                   ) -> Image.Image:
    raw = generate(prompt, refs, model, aspect)
    return Image.open(io.BytesIO(raw))


# --------------------------------------------------------------------------
# Figuren im Bild finden (fuer Thumbnails: Titel und Logo nicht auf Gesichter)
# --------------------------------------------------------------------------

DEFAULT_VISION_MODEL = "gemini-3.5-flash-lite"
DETECT_PROMPT = (
    "Find every cartoon character (animals, people, also reflections or "
    "pictures of characters) in this image. Return JSON only: a list of "
    'objects {"label": "<short name>", "humbi": <true only for the small '
    'bear cub wearing dark headphones>, "face": [ymin, xmin, ymax, xmax], '
    '"body": [ymin, xmin, ymax, xmax]} with coordinates normalized to '
    "0-1000. face = the head including ears, body = the whole visible "
    "character.")


def _box(v) -> tuple[float, float, float, float] | None:
    """[ymin, xmin, ymax, xmax] (0-1000) -> (x0, y0, x1, y1) als 0..1."""
    try:
        y0, x0, y1, x1 = (min(1000.0, max(0.0, float(c))) / 1000 for c in v)
    except (TypeError, ValueError):
        return None
    if x1 <= x0 or y1 <= y0:
        return None
    return (x0, y0, x1, y1)


def detect_characters(image: Path, model: str | None = None,
                      timeout: int = 60) -> list[dict]:
    """Figuren im Bild: [{"label", "humbi", "face", "body"}], Boxen als
    (x0, y0, x1, y1) im Bereich 0..1. Guenstiges Textmodell, kein Bild wird
    erzeugt. Bei jedem Fehler eine leere Liste (Thumbnail geht trotzdem)."""
    body = {"contents": [{"parts": [
        {"text": DETECT_PROMPT},
        {"inline_data": {"mime_type": "image/png", "data": base64.b64encode(
            _ref_png(Path(image), 768)).decode()}}]}],
        "generationConfig": {"responseMimeType": "application/json",
                             "temperature": 0}}
    model = model or DEFAULT_VISION_MODEL
    try:
        resp = requests.post(API_URL.format(model=model), timeout=timeout,
                             headers={"x-goog-api-key": api_key()}, json=body)
        resp.raise_for_status()
        text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
        items = json.loads(text)
    except Exception as e:  # noqa: BLE001
        print(f"  Figuren-Erkennung ({model}) nicht moeglich: "
              f"{str(e)[:200]}")
        return []
    out = []
    for it in items if isinstance(items, list) else []:
        if not isinstance(it, dict):
            continue
        face, body_box = _box(it.get("face")), _box(it.get("body"))
        if face is None and body_box is None:
            continue
        out.append({"label": str(it.get("label", "")),
                    "humbi": bool(it.get("humbi")),
                    "face": face or body_box, "body": body_box or face})
    return out
