"""Read playlists: Spotify Web API (your own account) or a CSV export (e.g. Exportify).

Spotify rules this follows (checked 2026-11-28, after the February 2026 Web API changes):
- Development-mode apps need the owner to have Premium and allow at most 5 users.
- Playlist tracks come from GET /playlists/{id}/items (each entry's track is under `item`;
  `track` is the deprecated name). Max 50 per page.
- That endpoint only returns tracks for playlists you own or collaborate on (403 otherwise).
- A user login is required (Authorization Code flow); the redirect URI must be a loopback IP
  like http://127.0.0.1:8888/callback ("localhost" is not allowed).
- `external_ids` (ISRC) was removed for dev-mode apps in February 2026 and restored in March
  2026; the code uses the ISRC when present and works without it.

Credentials come from .env: SPOTIFY_CLIENT_ID, SPOTIFY_CLIENT_SECRET.
"""

from __future__ import annotations

import base64
import csv
import json
import os
import re
import secrets
import time
import webbrowser
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

from .library import Track

API = "https://api.spotify.com/v1"
ACCOUNTS = "https://accounts.spotify.com"

COPY_HELP = (
    "Spotify only returns tracks for playlists you own or collaborate on. To use this one, open "
    "it in the Spotify app, select all tracks (Cmd+A), right-click > Add to playlist > New "
    "playlist, and use the link to your copy. Or export it to CSV (e.g. with Exportify) and run "
    "with --from csv:<file>."
)


class SpotifyError(RuntimeError):
    pass


class NotOwnedPlaylist(SpotifyError):
    pass


class NotLoggedIn(SpotifyError):
    pass


def playlist_id(url_or_id: str) -> str:
    text = url_or_id.strip()
    m = re.search(r"playlist[/:]([A-Za-z0-9]+)", text)
    if m:
        return m.group(1)
    if re.fullmatch(r"[A-Za-z0-9]{10,}", text):
        return text
    raise ValueError(f"Not a Spotify playlist link or id: {url_or_id!r}")


# --- auth --------------------------------------------------------------------------------

def _token_file(config) -> Path:
    return config.path("cache") / "spotify_token.json"


def _credentials() -> tuple[str, str]:
    cid, secret = os.environ.get("SPOTIFY_CLIENT_ID", ""), os.environ.get("SPOTIFY_CLIENT_SECRET", "")
    if not cid or not secret:
        raise NotLoggedIn("SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET are not set in .env.")
    return cid, secret


def _save_token(config, token: dict) -> None:
    path = _token_file(config)
    path.parent.mkdir(parents=True, exist_ok=True)
    token["expires_at"] = time.time() + int(token.get("expires_in", 3600)) - 60
    path.write_text(json.dumps(token))
    path.chmod(0o600)


def _token_request(data: dict) -> dict:
    import httpx

    cid, secret = _credentials()
    auth = base64.b64encode(f"{cid}:{secret}".encode()).decode()
    r = httpx.post(f"{ACCOUNTS}/api/token", data=data, headers={"Authorization": f"Basic {auth}"}, timeout=20)
    if r.status_code != 200:
        raise SpotifyError(f"Spotify token request failed (HTTP {r.status_code}): {r.text[:200]}")
    return r.json()


def login(config) -> None:
    """One-time browser login. Starts a tiny server on the redirect URI to receive the code."""
    cid, _ = _credentials()
    sp = config.section("spotify")
    redirect = sp.get("redirect_uri", "http://127.0.0.1:8888/callback")
    state = secrets.token_urlsafe(16)
    url = f"{ACCOUNTS}/authorize?" + urlencode(
        {"client_id": cid, "response_type": "code", "redirect_uri": redirect,
         "scope": sp.get("scopes", "playlist-read-private playlist-read-collaborative"), "state": state}
    )
    got: dict = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            q = parse_qs(urlparse(self.path).query)
            got.update({k: v[0] for k, v in q.items()})
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<h2>crate: Spotify login done. You can close this tab.</h2>")

        def log_message(self, *args):
            pass

    u = urlparse(redirect)
    server = HTTPServer((u.hostname or "127.0.0.1", u.port or 80), Handler)
    print(f"Opening Spotify login in your browser. If it doesn't open, visit:\n{url}")
    webbrowser.open(url)
    deadline = time.time() + 300
    while "code" not in got and "error" not in got and time.time() < deadline:
        server.timeout = 5
        server.handle_request()
    server.server_close()
    if got.get("state") != state or "code" not in got:
        raise SpotifyError(f"Spotify login failed: {got.get('error', 'no code received (timed out?)')}")
    _save_token(config, _token_request({"grant_type": "authorization_code", "code": got["code"], "redirect_uri": redirect}))
    print("Spotify login saved (private/cache/spotify_token.json).")


def access_token(config) -> str:
    path = _token_file(config)
    if not path.is_file():
        raise NotLoggedIn("Not logged in to Spotify. Run: crate spotify-login")
    token = json.loads(path.read_text())
    if time.time() >= token.get("expires_at", 0):
        new = _token_request({"grant_type": "refresh_token", "refresh_token": token["refresh_token"]})
        new.setdefault("refresh_token", token["refresh_token"])
        _save_token(config, new)
        token = new
    return token["access_token"]


# --- API -----------------------------------------------------------------------------------

class SpotifyApi:
    """Thin GET wrapper. Tests pass `get=` a fake that returns (status, json) per URL."""

    def __init__(self, config=None, get=None):
        self.config = config
        self._get = get

    def get(self, url: str, params: dict | None = None) -> dict:
        if not url.startswith("http"):
            url = API + url
        if params:
            url += ("&" if "?" in url else "?") + urlencode(params)
        for attempt in range(6):
            status, data, retry_after = self._fetch(url)
            if status in (429, 500, 502, 503, 504) and attempt < 5:
                # Rate limit or a temporary Spotify-side error: back off and retry.
                time.sleep(min(float(retry_after or 2 ** attempt), 60))
                continue
            if status == 403:
                raise NotOwnedPlaylist(COPY_HELP)
            if status == 401:
                raise NotLoggedIn("Spotify login expired or invalid. Run: crate spotify-login")
            if status >= 400:
                raise SpotifyError(f"Spotify API HTTP {status}: {str(data)[:200]}")
            return data
        raise SpotifyError("Spotify kept rate-limiting; try again later.")

    def _fetch(self, url: str):
        if self._get:
            out = self._get(url)
            return (out[0], out[1], None)
        import httpx

        r = httpx.get(url, headers={"Authorization": f"Bearer {access_token(self.config)}"}, timeout=30)
        try:
            data = r.json()
        except ValueError:
            data = {"text": r.text[:200]}
        return r.status_code, data, r.headers.get("Retry-After")


def read_spotify_playlist(api: SpotifyApi, url_or_id: str, on_page=None) -> tuple[dict, list[Track]]:
    pid = playlist_id(url_or_id)
    me = api.get("/me")
    meta = api.get(f"/playlists/{pid}", {"fields": "id,name,owner(id,display_name),collaborative"})
    owner = (meta.get("owner") or {}).get("id")
    if owner and me.get("id") and owner != me.get("id") and not meta.get("collaborative"):
        raise NotOwnedPlaylist(f"Playlist '{meta.get('name', pid)}' is owned by {owner}, not you. {COPY_HELP}")
    tracks: list[Track] = []
    url = f"/playlists/{pid}/items"
    params: dict | None = {"limit": 50, "offset": 0, "additional_types": "track"}
    total = None
    while url:
        page = api.get(url, params)
        params = None  # `next` already carries the query
        total = page.get("total", total)
        for entry in page.get("items", []) or []:
            item = entry.get("item") or entry.get("track")
            if not item or item.get("type", "track") != "track":
                continue
            artists = ", ".join(a.get("name", "") for a in item.get("artists", []) or [] if a.get("name"))
            tracks.append(
                Track(
                    key=f"spotify:{item.get('id') or len(tracks)}",
                    artist=artists,
                    title=item.get("name", ""),
                    album=(item.get("album") or {}).get("name", ""),
                    isrc=((item.get("external_ids") or {}).get("isrc") or ""),
                    url=(item.get("external_urls") or {}).get("spotify", ""),
                    tags_from="spotify",
                )
            )
        if on_page:
            on_page(len(tracks), total)
        url = page.get("next")
    return {"id": pid, "name": meta.get("name", ""), "owner": owner, "total": total}, tracks


# --- CSV ------------------------------------------------------------------------------------

_CSV_COLUMNS = {
    "artist": ["artist", "artists", "artist name(s)", "artist name", "artist names"],
    "title": ["title", "track", "track name", "name", "song"],
    "mix": ["mix", "version", "mix name"],
    "isrc": ["isrc"],
    "url": ["url", "link", "spotify link", "spotify url", "track uri", "uri"],
    "album": ["album", "album name"],
}


def read_csv_playlist(path: Path) -> list[Track]:
    with path.open(newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        lower = {h.strip().lower(): h for h in (reader.fieldnames or [])}
        cols = {k: next((lower[a] for a in alts if a in lower), None) for k, alts in _CSV_COLUMNS.items()}
        if not cols["title"]:
            raise ValueError(f"{path.name}: no title column (expected one of {_CSV_COLUMNS['title']})")
        out = []
        for n, row in enumerate(reader, 1):
            get = lambda k: (row.get(cols[k]) or "").strip() if cols[k] else ""  # noqa: E731
            url = get("url")
            if url.startswith("spotify:track:"):
                url = "https://open.spotify.com/track/" + url.rsplit(":", 1)[1]
            if not get("title"):
                continue
            out.append(Track(key=f"csv:{n}", artist=get("artist").replace(";", ","), title=get("title"),
                             mix=get("mix"), isrc=get("isrc"), album=get("album"), url=url, tags_from="csv"))
        return out


@dataclass
class PlaylistInput:
    name: str
    tracks: list[Track]
    source: str  # "spotify" or "csv"
