import asyncio
import json

import pytest

from crate import mcp_server
from crate.http import Http
from crate.library import load_library
from crate.quality import audit_paths
from crate.tagger import process

from fakes import LOOKUP_DB, FakeHttp, build_scene, standard_routes


@pytest.fixture
def tagged(project, config, cache, decoder, monkeypatch):
    monkeypatch.setenv("DISCOGS_TOKEN", "t")
    monkeypatch.setenv("LASTFM_API_KEY", "k")
    p = build_scene(project)
    decoder["Hikaru Utada - First Love.mp3"] = 20.0
    lib = load_library(config, cache)
    process(lib, config, cache, FakeHttp(standard_routes(LOOKUP_DB), cache), log=lambda *a: None)
    from pathlib import Path

    audit_paths([Path(t.path) for t in lib], config, cache)
    cache.set("vibes", next(t.key for t in lib if t.artist == "Bad Bunny"),
              {"vibes": ["peak-time", "perreo"], "energy": 5, "set_moment": "peak-time", "country": "", "language": ""})
    return p


def test_search_by_language_country_tag_and_grade(tagged):
    r = mcp_server.search_my_library("japanese")
    assert [t["title"] for t in r["tracks"]] == ["First Love"] and r["filters"] == {"language": "jpn"}
    r = mcp_server.search_my_library("spanish peak-time")
    assert [t["artist"] for t in r["tracks"]] == ["Bad Bunny"]
    assert mcp_server.search_my_library("deephouse")["tracks"][0]["title"] == "Rain"
    assert mcp_server.search_my_library("kerri chandler")["total"] == 2  # Initial + HQ copies
    assert {t["title"] for t in mcp_server.search_my_library("transcode")["tracks"]} == {"Rain"}
    assert mcp_server.search_my_library("japan")["filters"] == {"country": "JP"}
    assert mcp_server.search_my_library("House / Dance")["total"] >= 2


def test_quality_report(tagged):
    r = mcp_server.quality_report()
    assert r["audited"] == 7 and r["counts"]["Likely transcode"] == 1 and r["counts"]["Low bitrate"] == 1
    assert [c["title"] for c in r["top_upgrade_candidates"]][:2] == ["Rain", "Losing It"]


def test_build_buy_list_uses_cache_only(tagged):
    r = mcp_server.build_buy_list("rules", {"played_min": 5, "grades": "Low bitrate,Likely transcode"})
    assert [(i["artist"], i["category"]) for i in r["buy_list"]] == [("Fisher", "upgrade")]
    assert set(r["buy_list"][0]["links"]) == {"Bandcamp", "Beatport", "Traxsource", "Volumo", "Qobuz"}
    r2 = mcp_server.build_buy_list('rekordbox:"Peak"|rules')
    assert r2["counts"]["upgrade"] == 1


def test_tools_are_read_only_via_protocol(tagged):
    async def call():
        tools = await mcp_server.mcp.list_tools()
        res = await mcp_server.mcp.call_tool("search_my_library", {"query": "japanese"})
        q = await mcp_server.mcp.call_tool("quality_report", {})
        return tools, res, q

    tools, res, q = asyncio.run(call())
    names = {t.name for t in tools}
    assert names == {"search_my_library", "build_buy_list", "quality_report"}
    assert all(t.annotations.read_only_hint for t in tools)
    assert not res.is_error and json.loads(res.content[0].text)["total"] == 1
    assert json.loads(q.content[0].text)["audited"] == 7
