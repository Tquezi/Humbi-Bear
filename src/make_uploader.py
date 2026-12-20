"""
make_uploader.py
----------------
Uebergibt das fertige Video an Make, das es auf YouTube hochlaedt.

Warum Make? Videos, die ueber ein eigenes, nicht von Google geprueftes
API-Projekt hochgeladen werden, sperrt YouTube automatisch auf "privat".

Ablauf:
  1. Video und Thumbnail werden als Dateien an ein GitHub-Release des
     (privaten) Repos gehaengt.
  2. Fuer beide Dateien wird ein kurzlebiger Download-Link geholt
     (gueltig ca. 5 Minuten, kein Passwort noetig).
  3. Der Make-Webhook bekommt Links + Titel/Beschreibung/Tags. Make laedt
     die Dateien, laedt das Video auf YouTube hoch, setzt das Thumbnail und
     antwortet mit der YouTube-Video-ID.
  4. Das Release wird danach wieder geloescht.

Lehnt Make/YouTube den Upload ab (z. B. YouTube 403), wird zweimal mit
Pause erneut versucht. Klappt es dann noch nicht, bleibt das Release liegen
(UploadFailed) und run_pipeline.py versucht den Upload beim naechsten Lauf
erneut, ohne das Lied neu zu erzeugen.

Benoetigt (GitHub Actions setzt die ersten beiden automatisch):
  GITHUB_TOKEN, GITHUB_REPOSITORY, MAKE_WEBHOOK_URL
"""

import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

API = "https://api.github.com"
TAG_PREFIX = "video-upload-"


def _gh_headers() -> dict:
    token = os.environ.get("GITHUB_TOKEN", "")
    if not token:
        raise RuntimeError("GITHUB_TOKEN fehlt (laeuft nur in GitHub Actions).")
    return {"Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28"}


def _repo() -> str:
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if not repo:
        raise RuntimeError("GITHUB_REPOSITORY fehlt.")
    return repo


def _create_release(song_id: str) -> dict:
    tag = f"{TAG_PREFIX}{song_id}-{int(time.time())}"
    resp = requests.post(f"{API}/repos/{_repo()}/releases",
                         headers=_gh_headers(), timeout=60,
                         json={"tag_name": tag, "name": tag,
                               "body": "Temporaer fuer den YouTube-Upload.",
                               "prerelease": True})
    resp.raise_for_status()
    return resp.json()


def _upload_asset(release: dict, path: Path, content_type: str) -> dict:
    url = release["upload_url"].split("{")[0]
    with open(path, "rb") as f:
        resp = requests.post(url, params={"name": path.name},
                             headers={**_gh_headers(),
                                      "Content-Type": content_type},
                             data=f, timeout=600)
    resp.raise_for_status()
    return resp.json()


def _signed_url(asset: dict) -> str:
    resp = requests.get(asset["url"],
                        headers={**_gh_headers(),
                                 "Accept": "application/octet-stream"},
                        allow_redirects=False, timeout=60)
    if resp.status_code not in (301, 302, 303, 307, 308):
        raise RuntimeError(f"Kein Download-Link fuer {asset['name']} "
                           f"({resp.status_code}).")
    return resp.headers["Location"]


def _delete_release(release: dict) -> None:
    try:
        requests.delete(f"{API}/repos/{_repo()}/releases/{release['id']}",
                        headers=_gh_headers(), timeout=60)
        requests.delete(f"{API}/repos/{_repo()}/git/refs/tags/"
                        f"{release['tag_name']}",
                        headers=_gh_headers(), timeout=60)
    except requests.RequestException as e:
        print(f"  Hinweis: Release konnte nicht geloescht werden: {e}")


def cleanup_old_releases(max_age_hours: int = 24,
                         keep_ids: set | None = None) -> None:
    """Loescht liegengebliebene Upload-Releases (z. B. nach Abbruechen).
    keep_ids: Releases verschobener Uploads, die noch gebraucht werden."""
    keep_ids = keep_ids or set()
    try:
        resp = requests.get(f"{API}/repos/{_repo()}/releases",
                            headers=_gh_headers(), params={"per_page": 50},
                            timeout=60)
        resp.raise_for_status()
    except (requests.RequestException, RuntimeError):
        return
    limit = datetime.now(timezone.utc) - timedelta(hours=max_age_hours)
    for rel in resp.json():
        if not rel["tag_name"].startswith(TAG_PREFIX) or rel["id"] in keep_ids:
            continue
        created = datetime.fromisoformat(rel["created_at"].replace("Z", "+00:00"))
        if created < limit:
            _delete_release(rel)


class UploadFailed(RuntimeError):
    """Make/YouTube hat den Upload abgelehnt. Das Release mit den Dateien
    bleibt erhalten, damit ein spaeterer Lauf es ohne Neuerzeugung erneut
    hochladen kann."""

    def __init__(self, message: str, release: dict | None = None,
                 limit: bool = False):
        super().__init__(message)
        self.release = release
        self.limit = limit      # YouTube-Tageslimit erreicht


# Make schickt bei einem Fehler im Upload-Modul den Fehlertext von YouTube
# zurueck (Fehler-Route im Szenario). Beim Tageslimit nicht sofort
# wiederholen: abgelehnte Versuche zaehlen bei YouTube offenbar mit.
LIMIT_MARKERS = ("exceeded the number of videos", "[403]")


def _is_limit(text: str) -> bool:
    return any(m in text for m in LIMIT_MARKERS)


# Sekunden zwischen den Versuchen bei Make-Fehlern. Nur ein zweiter Versuch:
# meist ist das YouTube-Tageslimit der Grund, dann hilft schnelles
# Wiederholen nicht (siehe src/upload_budget.py).
RETRY_WAITS = [120]


def _send_to_make(hook: str, payload_for, meta: dict) -> str | None:
    """Schickt den Auftrag an Make. payload_for() baut den Auftrag jedes Mal
    neu (frische Download-Links). Bei einem Fehler von Make/YouTube (z. B.
    YouTube 403) wird nach einer Pause erneut versucht."""
    last = ""
    for attempt in range(len(RETRY_WAITS) + 1):
        if attempt:
            wait = RETRY_WAITS[attempt - 1]
            print(f"  Make/YouTube hat abgelehnt ({last[:80]}), neuer Versuch "
                  f"in {wait} s...")
            time.sleep(wait)
        print("  Sende an Make...")
        try:
            resp = requests.post(hook, json=payload_for(), timeout=290)
        except requests.Timeout:
            raise       # Make arbeitet evtl. noch: nicht doppelt schicken
        except requests.RequestException as e:
            last = f"Verbindung: {e}"
            continue
        body = resp.text.strip()
        if resp.status_code >= 400:
            last = f"Make-Webhook Fehler ({resp.status_code}): {body[:300]}"
            if _is_limit(body):
                raise UploadFailed(f"YouTube-Tageslimit erreicht: {body[:300]}",
                                   limit=True)
            continue
        video_id, data = None, {}
        try:
            data = json.loads(body)
            video_id = data.get("video_id") or data.get("id")
            if data.get("error"):
                last = f"Make meldet Fehler: {data['error']}"
                continue
        except json.JSONDecodeError:
            pass  # "Accepted" -> Make arbeitet noch
        if video_id:
            print(f"  Auf YouTube: https://youtu.be/{video_id}")
            privacy = data.get("privacy") if isinstance(data, dict) else None
            wanted = meta.get("privacy_status", "public")
            if privacy and privacy != wanted:
                print(f"  WARNUNG: YouTube meldet Sichtbarkeit '{privacy}' "
                      f"statt '{wanted}'. Bitte im YouTube Studio pruefen.")
        else:
            print(f"  Make hat uebernommen (Antwort: {body[:60]}).")
        return video_id
    raise UploadFailed(last)


def _payload(meta: dict, song_id: str, v_asset: dict, t_asset: dict):
    def build() -> dict:
        return {**meta, "song_id": song_id,
                "video_url": _signed_url(v_asset),
                "video_filename": v_asset["name"],
                "thumbnail_url": _signed_url(t_asset),
                "thumbnail_filename": t_asset["name"]}
    return build


def _hook() -> str:
    hook = os.environ.get("MAKE_WEBHOOK_URL", "")
    if not hook:
        raise RuntimeError("MAKE_WEBHOOK_URL ist nicht gesetzt.")
    return hook


def upload_via_make(video: Path, thumbnail: Path, meta: dict,
                    song_id: str) -> str | None:
    """Gibt die YouTube-Video-ID zurueck (oder None, wenn Make nur
    'Accepted' meldet, weil der Upload laenger dauert). Wirft UploadFailed
    (mit dem Release), wenn Make/YouTube den Upload ablehnt."""
    hook = _hook()
    release = _create_release(song_id)
    finished = False
    try:
        v_asset = _upload_asset(release, video, "video/mp4")
        t_asset = _upload_asset(release, thumbnail, "image/jpeg")
        try:
            video_id = _send_to_make(hook, _payload(meta, song_id, v_asset,
                                                    t_asset), meta)
        except UploadFailed as e:
            e.release = release
            raise
        finished = video_id is not None
        return video_id
    finally:
        # Bei klarer Rueckmeldung sofort aufraeumen, sonst beim naechsten
        # Lauf (Make braucht die Dateien evtl. noch kurz, oder der Upload
        # wird spaeter aus diesem Release wiederholt).
        if finished:
            _delete_release(release)


# --------------------------------------------------------------------------
# Verschobene Uploads (Release bleibt liegen, spaeter erneut versuchen)
# --------------------------------------------------------------------------

def get_release(release_id: int) -> dict:
    resp = requests.get(f"{API}/repos/{_repo()}/releases/{release_id}",
                        headers=_gh_headers(), timeout=60)
    resp.raise_for_status()
    return resp.json()


def _asset(release: dict, name: str) -> dict:
    for a in release.get("assets", []):
        if a["name"] == name:
            return a
    raise RuntimeError(f"Datei {name} fehlt im Release {release['tag_name']}.")


def stash_files(song_id: str, files: list[tuple[Path, str]]) -> dict:
    """Legt fertige Dateien in einem neuen Release ab, ohne sie an Make zu
    schicken (z. B. wenn das YouTube-Tageslimit gerade erreicht ist)."""
    release = _create_release(song_id)
    attach_files(release, files)
    return release


def attach_files(release: dict, files: list[tuple[Path, str]]) -> None:
    """Haengt weitere Dateien (z. B. den Short) an ein Release."""
    for path, ctype in files:
        _upload_asset(release, Path(path), ctype)


def download_asset(release: dict, name: str, dest: Path) -> Path:
    asset = _asset(release, name)
    resp = requests.get(_signed_url(asset), timeout=600)
    resp.raise_for_status()
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(resp.content)
    return dest


def upload_from_release(release: dict, video_name: str, thumb_name: str,
                        meta: dict, song_id: str) -> str | None:
    """Laedt ein schon fertiges Video aus einem Release erneut ueber Make
    hoch (ohne Neuerzeugung)."""
    v_asset = _asset(release, video_name)
    t_asset = _asset(release, thumb_name)
    return _send_to_make(_hook(), _payload(meta, song_id, v_asset, t_asset),
                         meta)


def delete_release(release: dict) -> None:
    _delete_release(release)
