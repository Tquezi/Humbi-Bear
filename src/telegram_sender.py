"""
telegram_sender.py
------------------
Schickt fertige Clips und Bilder ueber einen eigenen Telegram-Bot aufs
Handy (kostenlos). Von dort wird der Clip in TikTok gepostet.

Benoetigt (GitHub Secrets):
  TELEGRAM_BOT_TOKEN  = Token vom @BotFather
  TELEGRAM_CHAT_ID    = eigene Chat-ID (z. B. von @userinfobot)
Fehlt eines davon, wird einfach nichts geschickt.
"""

import html
import os
from pathlib import Path

import requests

MAX_UPLOAD_MB = 49          # Bot-API-Grenze: 50 MB


def enabled() -> bool:
    return bool(os.environ.get("TELEGRAM_BOT_TOKEN")
                and os.environ.get("TELEGRAM_CHAT_ID"))


def _call(method: str, data: dict, files: dict | None = None,
          timeout: int = 180) -> dict:
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    data = {"chat_id": os.environ["TELEGRAM_CHAT_ID"], **data}
    resp = requests.post(f"https://api.telegram.org/bot{token}/{method}",
                         data=data, files=files, timeout=timeout)
    try:
        body = resp.json()
    except ValueError:
        body = {"ok": False, "description": resp.text[:200]}
    if not body.get("ok"):
        raise RuntimeError(f"Telegram {method}: {body.get('description')}")
    return body["result"]


def esc(text: str) -> str:
    return html.escape(text, quote=False)


def send_message(text_html: str) -> None:
    _call("sendMessage", {"text": text_html[:4000], "parse_mode": "HTML",
                          "disable_web_page_preview": "true"})


def _too_big(path: Path) -> bool:
    return path.stat().st_size / 1024 / 1024 > MAX_UPLOAD_MB


def send_video(path: Path, caption_html: str = "", width: int | None = None,
               height: int | None = None, duration: float | None = None) -> None:
    if _too_big(path):
        send_message(f"Clip {esc(path.name)} ist zu groß für Telegram "
                     "(max. 50 MB). Er liegt im GitHub-Lauf unter Artifacts.")
        return
    data = {"caption": caption_html[:1000], "parse_mode": "HTML",
            "supports_streaming": "true"}
    if width and height:
        data.update(width=str(width), height=str(height))
    if duration:
        data["duration"] = str(int(round(duration)))
    with open(path, "rb") as f:
        _call("sendVideo", data, files={"video": (path.name, f, "video/mp4")},
              timeout=600)


def send_photo(path: Path, caption_html: str = "") -> None:
    with open(path, "rb") as f:
        _call("sendPhoto", {"caption": caption_html[:1000],
                            "parse_mode": "HTML"},
              files={"photo": (path.name, f)})


def send_document(path: Path, caption_html: str = "") -> None:
    """Datei ohne Telegram-Komprimierung (volle Aufloesung)."""
    if _too_big(path):
        return
    with open(path, "rb") as f:
        _call("sendDocument", {"caption": caption_html[:1000],
                               "parse_mode": "HTML"},
              files={"document": (path.name, f)}, timeout=600)


def send_audio(path: Path, caption_html: str = "", title: str = "",
               performer: str = "") -> None:
    """Hörprobe als abspielbare Audiodatei."""
    if _too_big(path):
        return
    data = {"caption": caption_html[:1000], "parse_mode": "HTML"}
    if title:
        data["title"] = title[:60]
    if performer:
        data["performer"] = performer[:60]
    with open(path, "rb") as f:
        _call("sendAudio", data, files={"audio": (path.name, f, "audio/mpeg")},
              timeout=300)
