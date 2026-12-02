import asyncio
import json
import sqlite3

import httpx
import pytest

from app.bindings_storage import Binding
from app.cwl_planner import DecisionStore
from ui_harness import GROUP, OWNER, Harness, tag_for


def test_classic_planner_permissions_readiness_and_stale_season(monkeypatch, tmp_path):
    original_backend = Harness.backend
    season = "season:2026-12"
    option_calls = []

    def backend(self, request):
        if not request.url.path.startswith("/cwl/planner"):
            return original_backend(self, request)
        if request.method == "POST":
            options = json.loads(request.content)
            option_calls.append(options)
            if options["season"] != season:
                return httpx.Response(409, json={"detail": "season changed"})
        club = self.players[0]["tag"]
        return httpx.Response(200, json={
            "status": "ok", "roundCount": 7, "totalSlots": 105, "seasonId": season, "teamSize": 15,
            "nextRound": 1, "currentPlace": 2, "projectedPlace": 5, "registrationKnown": True,
            "registration": self.players,
            "rounds": [{"number": n, "confirmedSchedule": n == 1, "mutable": n != 7,
                        "state": "preparation" if n != 7 else "warEnded",
                        "enemyName": "Enemy <&>", "enemySource": "registered", "enemyTownHalls": {18: 1},
                        "enemyLineup": [{"name": "Scout <&>", "townHallLevel": 18}],
                        "lineup": [{"name": "Team secret <&>", "tag": club, "townHallLevel": 18,
                                    "expectedStars": 1.8, "reason": "required", "readiness": "ready"}]}
                       for n in range(1, 8)],
            "rewards": [{"name": "Award <&>", "tag": club, "stars": 7, "starsToEight": 1,
                         "projectedFullReward": True, "plannedRounds": [1, 2, 3]}],
        })

    monkeypatch.setattr(Harness, "backend", backend)

    async def scenario():
        nonlocal season
        h = Harness(monkeypatch, tmp_path, count=20, own=4)
        tag, alt, other = (h.players[i]["tag"] for i in (0, 1, 8))
        await h.initialize()
        try:
            await h.text("/cwl")
            await h.click("cwplan:schedule:0:0")
            assert "105 мест" in h.screen["text"] and "Enemy &lt;&amp;&gt;" in h.screen["text"]
            assert not any(action.startswith(("cwplan:team:", "cwplan:rotation:")) for action in h.actions)
            await h.click("cwplan:enemy:1:0")
            assert "Scout &lt;&amp;&gt;" in h.screen["text"]
            await h.click("cwplan:rewards:1:0")
            assert "Award &lt;&amp;&gt;" in h.screen["text"] and "раунды 1, 2, 3" not in h.screen["text"]

            # A legacy, unverified leadership binding must not open the staff menu.
            with sqlite3.connect(h.storage.db_path) as db:
                db.execute("UPDATE linked_accounts SET token_verified=0 WHERE coc_player_tag=?", (tag,))
            await h.text(f"/cwlfix 1 {tag} required")
            assert "подтверждённый аккаунт" in h.screen["text"]
            await h.text("/staff")
            assert "cwplan:team:0:0" not in h.actions

            h.storage.upsert_binding(Binding(OWNER, GROUP, tag, None, "Captain", "2026-11-05", token_verified=True))
            await h.text("/staff")
            await h.click("cwplan:team:0:0")
            assert "Team secret &lt;&amp;&gt;" in h.screen["text"] and "5-е место" in h.screen["text"]
            await h.click("cwedit:list:1:0:-")
            await h.click(f"cwedit:pick:1:0:{tag}")
            await h.click(f"cwedit:set:1:0:{tag}_preferred")
            assert "Team secret" in h.screen["text"]
            assert option_calls[-1]["instructions"] == {"1": {tag: "preferred"}}
            await h.click("cwplan:fullrewards:1:0")
            assert "раунды 1, 2, 3" in h.screen["text"]
            await h.text(f"/cwlfix 1 {tag} required")
            assert "Закреплён" in h.screen["text"]
            await h.text(f"/cwlfix 7 {tag} required")
            assert "закрыт" in h.screen["text"]

            await h.text(f"/cwlready 1 {other} ready")
            assert "свой игровой аккаунт" in h.screen["text"]
            await h.text(f"/cwlready 2 {alt} heroes")
            assert "Герои улучшаются" in h.screen["text"]
            await h.text("/cwlplan")
            assert option_calls[-1]["instructions"] == {"1": {tag: "required"}}
            assert option_calls[-1]["readiness"] == {"2": {alt: "heroes"}}

            h.chat = GROUP
            await h.text("/cwlplan")
            assert "105 мест" in h.screen["text"]
            assert "Team secret" not in h.screen["text"]
            await h.text(f"/cwlfix 1 {tag} out")
            assert "Закреплён" not in h.screen["text"]
            h.chat = OWNER
            await h.text("/staff")
            await h.click("cwplan:team:0:0")
            await h.click("cwedit:list:1:0:-")
            h.players[0]["role"] = "member"
            await h.click(f"cwedit:pick:1:0:{tag}")
            assert "может руководство" in h.screen["text"]

            season = "season:2027-01"
            await h.text("/cwlplan")
            assert "105 мест" in h.screen["text"]
            assert option_calls[-1]["season"] == "season:2026-12"
            assert not h.errors
        finally:
            await h.shutdown()

    asyncio.run(scenario())


def test_round_decisions_are_persistent_and_cap_required_players(tmp_path):
    path = str(tmp_path / "cwl.db")
    store = DecisionStore(path)
    for index in range(15):
        store.put("#PPP", "season:2026-12", 1, tag_for(index), "instructions", "required", OWNER)
    with pytest.raises(ValueError, match="15"):
        store.put("#PPP", "season:2026-12", 1, tag_for(15), "instructions", "required", OWNER)
    store.put("#PPP", "season:2026-12", 2, tag_for(15), "instructions", "required", OWNER)
    store.put("#PPP", "season:2026-12", 1, tag_for(0), "instructions", "auto", OWNER)
    store.put("#PPP", "season:2026-12", 1, tag_for(15), "instructions", "required", OWNER)
    reopened = DecisionStore(path)
    assert len(reopened.load("#PPP", "season:2026-12")["instructions"][1]) == 15
    assert reopened.load("#PPP", "season:2027-01")["instructions"] == {}


def test_partial_rewards_are_lower_bounds():
    from app.cwl_planner import planner_screen
    payload = {"status": "ok", "roundCount": 1, "nextRound": 1,
               "rounds": [{"number": 1}], "rewards": [
                   {"name": "Player", "stars": 4, "partial": True,
                    "starsToEight": None, "projectedFullReward": None, "plannedRounds": []}]}
    text, _ = planner_screen(payload, "fullrewards", leader=True)
    assert "Звёзды текущей ЛВК: ≥4/8" in text
    assert "до 8: неизвестно" in text
