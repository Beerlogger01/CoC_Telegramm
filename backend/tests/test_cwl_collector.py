import asyncio
import pytest
from app import coc_client
from app import main as backend
from app.war_history import WarHistory


def test_cwl_saved_when_regular_war_endpoint_fails(monkeypatch, tmp_path):
    async def bad_regular(client, cache):
        raise RuntimeError("regular war unavailable in CWL")
    async def good_cwl(client, cache, *, include_all):
        return {"state": "inWar", "season": "2026-11", "rounds": [{"warTags": ["#G"]}]}, [
            {"state": "warEnded", "startTime": "20261105T120000Z", "_warTag": "#G",
             "clan": {"tag": "#P"}, "opponent": {"tag": "#Y"}},
        ]
    async def stop_after_one_cycle(seconds):
        raise asyncio.CancelledError
    history = WarHistory(str(tmp_path / "wars.db"))
    monkeypatch.setattr(coc_client.settings, "coc_clan_tag", "#P")
    monkeypatch.setattr(backend, "get_regular_war", bad_regular)
    monkeypatch.setattr(coc_client, "get_league_wars", good_cwl)
    monkeypatch.setattr(backend.asyncio, "sleep", stop_after_one_cycle)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(backend.collect_war_history(None, None, history))
    saved = history.completed()
    assert len(saved) == 1
    assert saved[0]["_warKind"] == "cwl"
    assert saved[0]["_seasonId"] == "season:2026-11"
