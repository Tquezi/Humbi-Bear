"""
tiktok_uploader.py
------------------
Postet den Hochformat-Clip automatisch auf TikTok, ueber Zernio
(zernio.com, frueher "Late"). Zernio ist eine von TikTok freigegebene
App: Clips duerfen damit oeffentlich gepostet werden (eine eigene,
nicht gepruefte TikTok-App duerfte nur privat posten).

Benoetigt (GitHub Secret):
  ZERNIO_API_KEY  = API-Key aus Zernio (Settings -> API Keys)
Fehlt er, wird der Clip wie bisher per Telegram geschickt.

Ablauf:
  1. TikTok-Konto in Zernio finden (oder settings.json -> tiktok ->
     account_id)
  2. Clip in den Zernio-Speicher laden (presign + PUT)
  3. Post anlegen und sofort veroeffentlichen
  4. kurz nachsehen, ob TikTok den Post angenommen hat (Link)

Einstellungen in settings.json -> tiktok:
  auto_post      true = automatisch posten
  account_id     leer = erstes aktives TikTok-Konto in Zernio
  privacy_level  PUBLIC_TO_EVERYONE (oeffentlich)
  allow_comment / allow_duet / allow_stitch  false (Kinder-Inhalte)
  made_with_ai   true (Kennzeichnung "KI-generiert")
"""

import os
import time
from pathlib import Path

import requests

API = "https://zernio.com/api/v1"


class TikTokError(RuntimeError):
    pass


class TikTokUnknown(TikTokError):
    """Unklar, ob der Post angelegt wurde -> nicht nochmal posten."""


def enabled(settings: dict) -> bool:
    cfg = settings.get("tiktok", {})
    return bool(cfg.get("auto_post", True)
                and os.environ.get("ZERNIO_API_KEY"))


def _headers() -> dict:
    return {"Authorization": f"Bearer {os.environ['ZERNIO_API_KEY']}",
            "Content-Type": "application/json"}


def _call(method: str, path: str, json_body: dict | None = None,
          timeout: int = 60, ok: tuple = (200, 201),
          once: bool = False) -> dict:
    """once=True: nur bei 429 wiederholen (sonst koennte ein Post doppelt
    entstehen, wenn Zernio ihn schon angelegt hat)."""
    last = ""
    for attempt in range(4):
        try:
            resp = requests.request(method, f"{API}{path}", headers=_headers(),
                                    json=json_body, timeout=timeout)
        except requests.RequestException as e:
            last = str(e)
            if once:
                raise TikTokUnknown(
                    f"Zernio hat nicht geantwortet ({last[:150]}). Der Post "
                    "ist vielleicht trotzdem online.") from e
            time.sleep(5 * (attempt + 1))
            continue
        if resp.status_code in ok or resp.status_code == 207:
            try:
                return resp.json()
            except ValueError:
                return {}
        last = f"{resp.status_code}: {resp.text[:300]}"
        if resp.status_code in (401, 403):
            raise TikTokError("Zernio lehnt den API-Key ab "
                              f"({last}). Bitte ZERNIO_API_KEY pruefen.")
        if resp.status_code in (400, 404, 409, 422):
            raise TikTokError(f"Zernio {method} {path}: {last}")
        if once and resp.status_code != 429:
            raise TikTokUnknown(f"Zernio-Serverfehler ({last}). Der Post ist "
                                "vielleicht trotzdem angelegt.")
        time.sleep(6 * (attempt + 1))      # 429 oder Serverfehler
    raise TikTokError(f"Zernio {method} {path} fehlgeschlagen ({last}).")


def _account_id(cfg: dict) -> str:
    if cfg.get("account_id"):
        return cfg["account_id"]
    data = _call("GET", "/accounts")
    accounts = data.get("accounts", data) if isinstance(data, dict) else data
    tiktok = [a for a in accounts or []
              if isinstance(a, dict) and a.get("platform") == "tiktok"]
    active = [a for a in tiktok if a.get("isActive", True)]
    if not active:
        raise TikTokError("In Zernio ist kein aktives TikTok-Konto verbunden "
                          "(zernio.com -> Accounts -> TikTok verbinden).")
    return active[0].get("_id") or active[0].get("id")


def _upload(video: Path) -> str:
    size = video.stat().st_size
    pre = _call("POST", "/media/presign",
                {"filename": video.name, "contentType": "video/mp4",
                 "size": size})
    if not pre.get("uploadUrl") or not pre.get("publicUrl"):
        raise TikTokError(f"Zernio presign ohne Upload-Adresse: {pre}")
    last = ""
    for attempt in range(3):
        try:
            with open(video, "rb") as fh:
                resp = requests.put(pre["uploadUrl"], data=fh,
                                    headers={"Content-Type": "video/mp4",
                                             "Content-Length": str(size)},
                                    timeout=300)
            if resp.status_code in (200, 201, 204):
                return pre["publicUrl"]
            last = f"{resp.status_code}: {resp.text[:200]}"
        except requests.RequestException as e:
            last = str(e)
        time.sleep(5 * (attempt + 1))
    raise TikTokError(f"Clip-Upload zu Zernio fehlgeschlagen ({last}).")


def _tiktok_entry(post: dict) -> dict:
    for p in post.get("platforms") or []:
        if isinstance(p, dict) and p.get("platform") == "tiktok":
            return p
    return {}


def _url_of(entry: dict) -> str | None:
    for key in ("platformPostUrl", "postUrl", "url", "permalink"):
        if entry.get(key):
            return entry[key]
    return None


def _error_of(entry: dict) -> str | None:
    for key in ("errorMessage", "error", "failureReason", "message"):
        val = entry.get(key)
        if val:
            return val if isinstance(val, str) else str(val)
    return None


def post_clip(video: Path, caption: str, settings: dict,
              cover_ms: int = 1000, wait_sec: int = 150) -> dict:
    """Postet den Clip. Gibt {"post_id", "url", "status"} zurueck.
    Wirft TikTokError, wenn der Post sicher fehlgeschlagen ist."""
    cfg = settings.get("tiktok", {})
    account = _account_id(cfg)
    media_url = _upload(Path(video))
    tt = {
        "privacy_level": cfg.get("privacy_level", "PUBLIC_TO_EVERYONE"),
        "allow_comment": bool(cfg.get("allow_comment", False)),
        "allow_duet": bool(cfg.get("allow_duet", False)),
        "allow_stitch": bool(cfg.get("allow_stitch", False)),
        "content_preview_confirmed": True,
        "express_consent_given": True,
        "video_made_with_ai": bool(cfg.get("made_with_ai", True)),
        "video_cover_timestamp_ms": int(cover_ms),
    }
    body = {
        "content": caption[:2200],
        "mediaItems": [{"type": "video", "url": media_url}],
        "platforms": [{"platform": "tiktok", "accountId": account}],
        "tiktokSettings": tt,
        "publishNow": True,
    }
    data = _call("POST", "/posts", body, timeout=120, once=True)
    post = data.get("post", data) if isinstance(data, dict) else {}
    post_id = post.get("_id") or post.get("id")
    entry = _tiktok_entry(post)
    status = entry.get("status") or post.get("status") or "unbekannt"
    url = _url_of(entry)
    if status == "failed":
        raise TikTokError(f"TikTok hat den Post abgelehnt: "
                          f"{_error_of(entry) or 'ohne Grund'}")

    # TikTok verarbeitet Videos etwas; kurz auf den Link warten
    deadline = time.time() + wait_sec
    while post_id and not url and status not in ("failed",) \
            and time.time() < deadline:
        time.sleep(15)
        try:
            got = _call("GET", f"/posts/{post_id}", timeout=30)
        except TikTokError as e:
            print(f"  TikTok-Status nicht abrufbar: {e}")
            break
        post = got.get("post", got) if isinstance(got, dict) else {}
        entry = _tiktok_entry(post)
        status = entry.get("status") or post.get("status") or status
        url = _url_of(entry)
        if status == "failed":
            raise TikTokError(f"TikTok hat den Post abgelehnt: "
                              f"{_error_of(entry) or 'ohne Grund'}")
        if status == "published" and url:
            break
    return {"post_id": post_id, "url": url, "status": status}
