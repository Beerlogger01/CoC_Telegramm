import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app import cwl_scout as scout


def test_budget_refresh_restart_season_and_stale_reader(tmp_path, monkeypatch):
    hist = SimpleNamespace(path=tmp_path / "wars.db")
    now = [1000000]
    monkeypatch.setattr(scout.time, "time", lambda: now[0])
    fetch = AsyncMock(side_effect=lambda _,cache,tag: {"tag":tag, "townHallLevel":17})
    monkeypatch.setattr(scout.coc, "get_player", fetch)
    group = {"seasonId":"one","state":"inWar","clans":[{"tag":"enemy","members":[{"tag":str(i)} for i in range(19)]}]}
    def tick(g):
        asyncio.run(scout.collect(None,None,hist,"home",g))
    tick(group)
    assert fetch.await_count == 12
    tick(group)
    tick(group)
    assert fetch.await_count == 19
    assert len(scout.access(hist.path,"home","one")) == 19
    tick({**group,"seasonId":"two"})
    assert not scout.access(hist.path,"home","one")
    assert len(scout.access(hist.path,"home","two")) == 12
    tick({"state":"unavailable"})
    assert len(scout.access(hist.path,"home","two")) == 12
    now[0] += 3*scout.DAY
    tick({"state":"unavailable"})
    assert not scout.access(hist.path,"home","two")
