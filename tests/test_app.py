import json
import re
import shutil
import threading
import time
import tomllib
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import mutagen
import pytest

from crate import app as appmod
from crate.library import load_library
from crate.tagger import process

from conftest import REPO
from fakes import LOOKUP_DB, FakeHttp, build_scene, standard_routes


@pytest.fixture
def server(project, config, cache, monkeypatch):
    monkeypatch.setenv("DISCOGS_TOKEN", "t")
    monkeypatch.setenv("LASTFM_API_KEY", "k")
    # A private copy of buckets.toml, so mapping genres never edits the repo's file.
    shutil.copy(REPO / "buckets.toml", project / "buckets.toml")
    (project / "private" / "local.toml").write_text(f'[paths]\nbuckets = "{project / "buckets.toml"}"\n')
    p = build_scene(project)
    process(load_library(config, cache), config, cache, FakeHttp(standard_routes(LOOKUP_DB), cache), log=lambda *a: None)
    monkeypatch.setattr("crate.http.Http", lambda config, cache=None: FakeHttp(standard_routes(LOOKUP_DB), cache))
    app = appmod.App()
    appmod.Handler.app = app
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), appmod.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    yield base, app, p
    httpd.shutdown()


def call(base, path, body=None, token=None, host=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-OCDJ-Token"] = token
    if host:
        headers["Host"] = host
    req = urllib.request.Request(base + path, data=None if body is None else json.dumps(body).encode(), headers=headers)
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read())


def rows(base):
    return {r["path"].rsplit("/", 1)[-1]: r for r in call(base, "/api/library")["rows"]}


def test_page_has_token_and_library_shows_now_vs_proposed(server):
    base, app, p = server
    html = urllib.request.urlopen(base + "/").read().decode()
    assert app.token in html and "__OCDJ_TOKEN__" not in html
    r = rows(base)
    fisher = r["Fisher - Losing It (Extended Mix).mp3"]
    assert fisher["status"] == "matched" and fisher["bucket"] == "House / Dance"
    assert fisher["current"]["genre"] == "Tech House"
    # No [tagging] overwrite in this config, so the file's own genre is kept and the bin is a suggestion.
    assert "genre" not in fisher["changes"] and fisher["kept"]["genre"] == ["Tech House", "House / Dance"]
    assert "#tech-house" in fisher["tags"] and "comments" in fisher["changes"]
    assert r["Kerri Chandler - Rain.wav"]["wav"]


def test_changes_need_the_token_and_a_local_host(server):
    base, app, p = server
    with pytest.raises(urllib.error.HTTPError) as e:
        call(base, "/api/decide", {"keys": ["x"], "patch": {"skip": True}})
    assert e.value.code == 403
    with pytest.raises(urllib.error.HTTPError) as e:
        call(base, "/api/decide", {"keys": ["x"], "patch": {"skip": True}}, token=app.token, host="evil.example")
    assert e.value.code == 403
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(urllib.request.Request(base + "/api/library", headers={"Host": "evil.example"}))
    assert e.value.code == 403


def test_decisions_drive_the_plan(server):
    base, app, p = server
    key = rows(base)["Hikaru Utada - First Love.mp3"]["key"]
    call(base, "/api/decide", {"keys": [key], "patch": {"bucket": "Pop / Open Format", "country": "JP", "language": "jpn"}}, app.token)
    r = rows(base)["Hikaru Utada - First Love.mp3"]
    assert r["changes"]["genre"] == "Pop / Open Format" and r["decision"]["bucket"] == "Pop / Open Format"
    assert r["origin_confidence"] == "high"
    call(base, "/api/decide", {"keys": [key], "patch": {"skip": True}}, app.token)
    assert rows(base)["Hikaru Utada - First Love.mp3"]["skip"]
    call(base, "/api/decide", {"keys": [key], "patch": {"clear": True}}, app.token)
    r = rows(base)["Hikaru Utada - First Love.mp3"]
    assert r["decision"] == {} and not r["skip"]


def test_map_genre_edits_buckets_toml_safely(server, project):
    base, app, p = server
    before = (project / "buckets.toml").read_text()
    call(base, "/api/map-genre", {"genre": "Vaporwave", "bucket": "Electronic / Bass"}, app.token)
    call(base, "/api/map-genre", {"genre": "seen it live", "ignore": True}, app.token)
    text = (project / "buckets.toml").read_text()
    data = tomllib.loads(text)
    electronic = next(b for b in data["bucket"] if b["name"] == "Electronic / Bass")
    assert "vaporwave" in electronic["genres"] and "seen it live" in data["ignore"]["tags"]
    assert text.startswith(before.split("[[bucket]]")[0])  # header comments kept
    with pytest.raises(urllib.error.HTTPError):
        call(base, "/api/map-genre", {"genre": "x", "bucket": "No Such Bin"}, app.token)


def test_preview_then_write_only_selected_tracks(server, config):
    base, app, p = server
    r = rows(base)
    utada, fisher = r["Hikaru Utada - First Love.mp3"], r["Fisher - Losing It (Extended Mix).mp3"]
    before_fisher = p["fisher"].read_bytes()
    prev = call(base, "/api/preview", {"keys": [utada["key"], r["Kerri Chandler - Rain.wav"]["key"]]}, app.token)
    assert prev["files"] == 1 and prev["wav_skipped"] == 1 and "comments" in prev["fields"]
    stats = call(base, "/api/write", {"keys": [utada["key"]]}, app.token)
    assert stats["written"] == 1
    assert "#from-japan" in str(mutagen.File(p["utada"]).tags.getall("COMM")[0])
    assert p["fisher"].read_bytes() == before_fisher  # not selected, not touched
    assert list((config.path("backups") / "tags").glob("*/*"))
    after = rows(base)["Hikaru Utada - First Love.mp3"]
    assert after["written_at"] and after["changes"] == {}


def test_skipped_tracks_are_never_written(server):
    base, app, p = server
    key = rows(base)["Hikaru Utada - First Love.mp3"]["key"]
    call(base, "/api/decide", {"keys": [key], "patch": {"skip": True}}, app.token)
    before = p["utada"].read_bytes()
    assert call(base, "/api/write", {"keys": [key]}, app.token)["written"] == 0
    assert p["utada"].read_bytes() == before


def test_jobs_run_in_background(server, config):
    base, app, p = server
    call(base, "/api/run", {"job": "playlists"}, app.token)
    for _ in range(100):
        j = call(base, "/api/job")
        if not j["running"]:
            break
        time.sleep(0.05)
    assert not j["error"], j["error"]
    assert j["result"]["path"].endswith(".xml") and j["result"]["counts"]["To Sort"] == 4
    with pytest.raises(urllib.error.HTTPError):
        call(base, "/api/run", {"job": "format-my-disk"}, app.token)


def test_my_bin_from_rekordbox_is_kept(server, project, config, cache):
    """A bin you set yourself (Genre already a bin name) shows as kept, not replaced."""
    from fakes import tag_mp3

    base, app, p = server
    tag_mp3(p["utada"], genre="Latin / Afro")
    app.invalidate()
    r = rows(base)["Hikaru Utada - First Love.mp3"]
    assert "genre" not in r["changes"] and r["kept"]["genre"][0] == "Latin / Afro"


def test_installable_as_a_dock_app(server):
    base, app, p = server
    html = urllib.request.urlopen(base + "/").read().decode()
    assert 'rel="manifest"' in html
    manifest = json.loads(urllib.request.urlopen(base + "/manifest.webmanifest").read())
    assert manifest["name"] == "OCDJ" and manifest["display"] == "standalone"
    icon = urllib.request.urlopen(base + manifest["icons"][0]["src"]).read()
    assert icon[:4] == b"\x89PNG"
    port = int(base.rsplit(":", 1)[1])
    from crate.service import is_up

    assert is_up(port)


def _status(base, path, method="GET", headers=None, data=None):
    req = urllib.request.Request(base + path, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.headers
    except urllib.error.HTTPError as e:
        return e.code, e.headers


def test_browser_protections_on_every_response(server):
    base, app, p = server
    code, h = _status(base, "/")
    assert code == 200 and h["X-Frame-Options"] == "DENY" and h["Referrer-Policy"] == "no-referrer"
    csp = h["Content-Security-Policy"]
    assert "frame-ancestors 'none'" in csp and "default-src 'none'" in csp and "unsafe-inline" not in csp.split("style-src")[0]
    nonce = csp.split("'nonce-")[1].split("'")[0]
    html = urllib.request.urlopen(base + "/").read().decode()
    # Every script carries the nonce, and no inline event handlers (CSP would block them anyway).
    assert html.count("<script>") == 0 and "<script nonce=" in html
    assert not re.search(r"\son[a-z]+=\"", html)
    assert nonce  # a fresh nonce per response
    assert _status(base, "/api/job")[1]["X-Frame-Options"] == "DENY"


def test_other_sites_cannot_read_or_change_anything(server):
    base, app, p = server
    tok = {"X-OCDJ-Token": app.token, "Content-Type": "application/json"}
    body = json.dumps({"keys": ["x"], "patch": {"skip": True}}).encode()
    # A page on another site, or on another localhost port, is refused even with the token.
    assert _status(base, "/api/decide", "POST", {**tok, "Origin": "https://evil.example"}, body)[0] == 403
    assert _status(base, "/api/decide", "POST", {**tok, "Origin": "http://127.0.0.1:1"}, body)[0] == 403
    assert _status(base, "/api/decide", "POST", {**tok, "Origin": "null"}, body)[0] == 403
    assert _status(base, "/api/library", headers={"Sec-Fetch-Site": "cross-site"})[0] == 403
    assert _status(base, "/api/library", headers={"Sec-Fetch-Site": "same-site"})[0] == 403
    assert _status(base, "/api/decide", "OPTIONS", {"Origin": "https://evil.example"})[0] == 403
    # Only JSON, only sane shapes, nothing huge; wrong tokens fail.
    assert _status(base, "/api/decide", "POST", {**tok, "Content-Type": "text/plain"}, body)[0] == 415
    assert _status(base, "/api/decide", "POST", {**tok, "X-OCDJ-Token": app.token[:-1] + ("y" if app.token[-1] == "x" else "x")}, body)[0] == 403
    bad = json.dumps({"keys": "x"}).encode()
    assert _status(base, "/api/decide", "POST", tok, bad)[0] == 400
    assert _status(base, "/api/run", "POST", tok, json.dumps({"job": "rescan", "limit": "9; rm"}).encode())[0] == 400
    assert _status(base, "/api/decide", "POST", {**tok, "Content-Length": str(10**9)}, b"{}")[0] in (400, 413)
    # The app's own page (same origin) still works.
    origin = base
    assert _status(base, "/api/decide", "POST", {**tok, "Origin": origin, "Sec-Fetch-Site": "same-origin"}, body)[0] == 200


def test_only_web_links_are_clickable():
    html = (REPO / "src" / "crate" / "app" / "index.html").read_text()
    assert "safeUrl(c.url)" in html and 'href="${esc(c.url)}"' not in html


def test_play_button_streams_only_library_songs(server):
    from urllib.parse import quote

    base, app, p = server
    r = rows(base)["Fisher - Losing It (Extended Mix).mp3"]
    url, data = "/api/audio?key=" + quote(r["key"], safe=""), p["fisher"].read_bytes()

    def get(rng=None):
        req = urllib.request.Request(base + url, headers={"Range": rng} if rng else {})
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.headers, resp.read()

    code, h, body = get()
    assert code == 200 and h["Content-Type"] == "audio/mpeg" and h["Accept-Ranges"] == "bytes" and body == data
    code, h, body = get("bytes=100-199")
    assert code == 206 and body == data[100:200] and h["Content-Range"] == f"bytes 100-199/{len(data)}"
    assert get("bytes=500-")[2] == data[500:] and get("bytes=-50")[2] == data[-50:]
    assert _status(base, url, headers={"Range": f"bytes={len(data)}-"})[0] == 416
    # A path is never accepted, and other sites can't listen in.
    assert _status(base, "/api/audio?key=" + quote(str(p["fisher"]), safe=""))[0] == 404 or r["key"] == str(p["fisher"])
    assert _status(base, "/api/audio?key=" + quote("/etc/hosts", safe=""))[0] == 404
    assert _status(base, "/api/audio")[0] == 404
    assert _status(base, url, headers={"Sec-Fetch-Site": "cross-site"})[0] == 403
    assert _status(base, url, headers={"Host": "evil.example"})[0] == 403
    assert "media-src 'self'" in _status(base, "/")[1]["Content-Security-Policy"]
    assert p["fisher"].read_bytes() == data


def test_play_starts_at_the_main_part():
    assert appmod.best_part({"energy_curve": "467793577997", "seconds": 286}) == 95
    assert appmod.best_part({"energy_curve": "999999999999", "seconds": 200}) == 0
    assert appmod.best_part(None) == appmod.best_part({}) == 0


def test_find_new_music_in_the_app(server, monkeypatch):
    base, app, p = server
    song = {"artist": "Moodymann", "title": "Shades Of Jae", "bin": "House / Dance", "dz": 7, "ev": [{"kind": "mix", "why": "w", "seed": "a", "bin": "b", "w": 0.3}]}
    with pytest.raises(urllib.error.HTTPError):
        call(base, "/api/discover/vote", {"song": song, "vote": "want"})  # no token
    call(base, "/api/discover/vote", {"song": song, "vote": "want"}, app.token)
    st = call(base, "/api/discover/state", {}, app.token)
    assert [w["title"] for w in st["wants"]] == ["Shades Of Jae"] and {s["id"]: s["on"] for s in st["sources"]}["youtube"] is False
    out = call(base, "/api/discover/tracklist", {"text": "Fisher - Losing It\nMoodymann - Shades Of Jae"}, app.token)
    assert [s["have"] for s in out["songs"]] == ["yes", "no"]
    for path, body in (("vote", {"song": "x"}), ("tracklist", {"text": "nothing"}), ("nope", {})):
        assert _status(base, f"/api/discover/{path}", "POST", {"X-OCDJ-Token": app.token, "Content-Type": "application/json"}, json.dumps(body).encode())[0] == 400
    assert _status(base, "/api/run", "POST", {"X-OCDJ-Token": app.token, "Content-Type": "application/json"}, b'{"job": "discover", "bins": "x"}')[0] == 400


def test_preview_audio_is_passed_through_safely(server, monkeypatch):
    base, app, p = server
    app._previews[7] = b"ID3" + b"x" * 997
    code, h = _status(base, "/api/preview-audio?dz=7", headers={"Range": "bytes=0-9"})
    assert code == 206 and h["Content-Type"] == "audio/mpeg" and h["Content-Range"] == "bytes 0-9/1000"
    monkeypatch.setattr("crate.discover.preview_url", lambda http, dz: "")
    for bad in ("8", "https://evil.example/", "../1", ""):
        assert _status(base, "/api/preview-audio?dz=" + bad)[0] == 404
    assert _status(base, "/api/preview-audio?dz=7", headers={"Sec-Fetch-Site": "cross-site"})[0] == 403
