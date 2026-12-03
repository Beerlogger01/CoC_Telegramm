import asyncio
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from app import coc_client
from app.selection import SelectionStore
from app.war_history import WarHistory

CLAN = "#P"
PLAYER = "#L"
OTHER = "#Q"


def season(month=None, *, tags=(), state="inWar"):
    return {
        "state": state, "season": month,
        "rounds": [{"warTags": [tag]} for tag in tags] + [{"warTags": ["#0"]}] * (7 - len(tags)),
        "clans": [{"tag": CLAN, "members": [{"tag": PLAYER, "name": "Player"}]}],
    }


def war(tag, started, state="warEnded", stars=3):
    return {"_warKind": "cwl", "_warTag": tag, "startTime": started, "state": state, "teamSize": 1,
            "attacksPerMember": 1,
            "opponent": {"tag": CLAN, "stars": stars, "members": [
                {"tag": PLAYER, "townhallLevel": 17,
                 "attacks": [{"attackerTag": PLAYER, "defenderTag": OTHER, "order": 1, "stars": stars}]}]},
            "clan": {"tag": "#Y", "stars": 0, "members": [{"tag": OTHER, "townhallLevel": 17}]}}


def test_rollover_new_group_partial_fetch_and_api_error(monkeypatch, tmp_path):
    path = str(tmp_path / "wars.db")
    history = WarHistory(path)
    policy = SelectionStore(str(tmp_path / "selection.db"))
    old_tags = ["#G", "#R", "#Y"]
    old_wars = {tag: war(tag, f"2026110{number}T120000Z") for number, tag in enumerate(old_tags, 1)}
    new_tags = ["#J", "#C", "#U"]
    new_wars = {tag: war(tag, f"2026120{number}T120000Z") for number, tag in enumerate(new_tags, 1)}
    group, available = season("2026-11", tags=old_tags), old_wars

    async def fetch(client, cache, key, url):
        if "leaguegroup" in url:
            if group is None:
                raise coc_client.ForbiddenError()
            return group
        if key.startswith("cwl-war:"):
            result = available.get(key.removeprefix("cwl-war:"))
            if result is not None:
                return result
        raise coc_client.NotFoundError()

    async def clan(*args):
        return {"tag": CLAN, "memberList": [{"tag": PLAYER, "name": "Player", "townHallLevel": 17}]}

    async def profile(*args):
        return {"tag": PLAYER, "townHallLevel": 17, "warPreference": "in"}

    monkeypatch.setattr(coc_client.settings, "coc_clan_tag", CLAN)
    monkeypatch.setattr(coc_client, "fetch_with_cache", fetch)
    monkeypatch.setattr(coc_client, "get_clan", clan)
    monkeypatch.setattr(coc_client, "get_player", profile)

    def analysis():
        return asyncio.run(coc_client.get_next_war_analysis(None, None, history, policy, mode="cwl"))

    past = analysis()
    assert past["categories"]["bonus"][0]["cwlCurrent"]["stars"] == 9
    assert past["allPlayers"][0]["cwlHistory"] == {}
    group, available = season("2026-12", state="preparation"), {}
    fresh = analysis()
    assert fresh["cwlSeason"]["seasonId"] == "season:2026-12"
    assert fresh["allPlayers"][0]["cwlCurrent"]["starsToEight"] == 8
    assert fresh["allPlayers"][0]["cwlCurrent"]["playedRounds"] == 0
    assert fresh["allPlayers"][0]["cwlHistory"]["stars"] == 9
    assert fresh["categories"]["bonus"] == []

    group, available = season("2026-12", tags=new_tags), {new_tags[0]: new_wars[new_tags[0]]}
    partial = analysis()
    assert partial["cwlSeason"]["partial"]
    assert partial["allPlayers"][0]["cwlCurrent"]["stars"] == 3
    assert partial["categories"]["bonus"] == []
    available[new_tags[1]] = {**war(new_tags[1], "20261202T120000Z", "inWar", 1)}
    assert analysis()["allPlayers"][0]["cwlCurrent"]["stars"] == 4
    group, available = season("2026-12", tags=new_tags[:1]), {}
    partial_report = asyncio.run(coc_client.get_cwl_summary(None, None, history))
    assert partial_report["missingWars"] == 2 and partial_report["partial"]
    assert partial_report["playerProgress"][PLAYER]["stars"] == 3
    group = season("2026-12", tags=new_tags)
    available = new_wars
    assert analysis()["categories"]["bonus"][0]["cwlCurrent"]["playedRounds"] == 3

    history = WarHistory(path)
    available = {}
    persisted = analysis()
    assert persisted["allPlayers"][0]["cwlCurrent"]["stars"] == 9
    assert persisted["allPlayers"][0]["cwlHistory"]["wars"] == 3
    assert len(history.completed(100)) == 6
    report = asyncio.run(coc_client.get_cwl_summary(None, None, history))
    assert report["playerProgress"][PLAYER]["starsToEight"] == 0
    assert [row["season"] for row in report["pastSeasons"]] == ["2026-11"]

    group = None
    unavailable = analysis()
    assert unavailable["cwlState"] == "unavailable"
    assert unavailable["allPlayers"][0]["cwlCurrent"] is None
    assert unavailable["categories"]["bonus"] == []
    assert unavailable["allPlayers"][0]["cwlHistory"]["wars"] == 3
    group = {"state": "notInWar"}
    assert analysis()["allPlayers"][0]["cwlHistory"]["wars"] == 6
    group = None
    assert analysis()["allPlayers"][0]["cwlHistory"]["wars"] == 6


def test_fallback_identity_uses_overlap_across_restarts_and_rejects_conflict(tmp_path):
    path = str(tmp_path / "wars.db")
    store = WarHistory(path)
    first = war("#G", "20261101T120000Z", "inWar", 1)
    ended = war("#G", "20261101T120000Z")
    assert store.cwl.sync(CLAN, season(tags=["#R", "#G"]), [first])[0] == "war:#R"
    store = WarHistory(path)
    incomplete_group = season("2026-11", tags=["#0", "#G"])
    season_id, records, round_map = store.cwl.sync(CLAN, incomplete_group, [ended])
    assert season_id == "war:#R"
    assert records[0]["_round"] == 2 and records[0]["state"] == "warEnded"
    assert round_map == {"#R": 1, "#G": 2}
    assert store.cwl.sync(CLAN, incomplete_group, [first])[1][0]["state"] == "warEnded"
    assert store.cwl.sync(CLAN, season("2026-12", tags=["#0", "#G"]), []) == (None, [], {})


def test_get_current_retains_fallback_identity_without_mistaking_it_for_api_id(monkeypatch, tmp_path):
    history = WarHistory(str(tmp_path / "wars.db"))
    group = season(tags=["#R"])

    async def fetch(client, cache, key, url):
        if "leaguegroup" in url:
            return group
        return war("#R", "20261101T120000Z")

    monkeypatch.setattr(coc_client.settings, "coc_clan_tag", CLAN)
    monkeypatch.setattr(coc_client, "fetch_with_cache", fetch)
    result, wars = asyncio.run(coc_client.get_current_cwl(None, None, history))
    assert result["seasonId"] == wars[0]["_seasonId"] == "war:#R"
    assert result["apiSeason"] is None
    group["seasonId"] = "2026-11"
    result, _ = asyncio.run(coc_client.get_current_cwl(None, None, history))
    assert result["seasonId"] == "war:#R"
    assert result["apiSeason"] == "2026-11"


def test_legacy_migration_retains_unknown_season_and_reconciles_exact_tag(tmp_path):
    path = tmp_path / "wars.db"
    old = war(None, "20261001T120000Z")
    identified = war("#G", "20261101T120000Z")
    identified.pop("_warKind")  # Earlier collectors could save the CWL tag without a kind.
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA wal_autocheckpoint=0")
        conn.execute("""CREATE TABLE wars(
            id TEXT PRIMARY KEY, started TEXT NOT NULL, state TEXT NOT NULL,
            captured TEXT NOT NULL, payload TEXT NOT NULL)""")
        for row in (old, identified):
            conn.execute("INSERT INTO wars VALUES (?,?,?,?,?)",
                         (row["startTime"], row["startTime"], "warEnded", row["startTime"], json.dumps(row)))
        conn.commit()
        assert Path(f"{path}-wal").exists()
        history = WarHistory(str(path))
    backup = Path(f"{path}.pre-cwl-v1.bak")
    with sqlite3.connect(backup) as conn:
        assert conn.execute("SELECT COUNT(*) FROM wars").fetchone()[0] == 2
    assert all(row.get("_seasonId") is None for row in history.cwl_archived(CLAN))
    season_id, records, _ = history.cwl.sync(CLAN, season("2026-11", tags=["#G"]), [])
    assert [row["_warTag"] for row in records] == ["#G"]
    assert records[0]["_seasonId"] == season_id
    before = backup.read_bytes()
    reopened = WarHistory(str(path))
    assert backup.read_bytes() == before
    assert len(reopened.cwl_archived(CLAN)) == 2
    assert sum(row.get("_seasonId") is None for row in reopened.cwl_archived(CLAN)) == 1


def test_unneeded_opponent_details_removed_after_group_rollover(tmp_path):
    history = WarHistory(str(tmp_path / "wars.db"))
    opponent_round = war("#G", "20261101T120000Z", "inWar")
    opponent_round["opponent"]["tag"] = "#J"
    previous_group = season("2026-11", tags=["#G"])
    _, live_rounds, _ = history.cwl.sync(CLAN, previous_group, [opponent_round])
    assert live_rounds[0]["opponent"]["members"]
    history.cwl.sync(CLAN, season("2026-12", state="preparation"), [])
    with closing(sqlite3.connect(history.path)) as conn:
        payload = json.loads(conn.execute("SELECT payload FROM cwl_rounds WHERE war_tag='#G'").fetchone()[0])
    assert payload["opponent"]["stars"] == 3
    assert "members" not in payload["opponent"]
    assert "members" not in payload["clan"]


def test_seven_finished_rounds_survive_repoll_and_late_previous_season(tmp_path):
    history = WarHistory(str(tmp_path / "wars.db"))
    tags = ["#G", "#R", "#Y", "#J", "#C", "#U", "#V"]
    group = season("2026-11", tags=tags)
    wars = [war(tag, f"2026110{i}T120000Z", stars=2) for i, tag in enumerate(tags, 1)]
    for _ in range(2):
        season_id, records, mapping = history.cwl.sync(CLAN, group, wars)
    assert list(mapping.values()) == list(range(1, 8))
    current = coc_client.current_cwl_players({"seasonId": season_id}, records, CLAN)
    assert (current[PLAYER]["wars"], current[PLAYER]["stars"], current[PLAYER]["starsToEight"]) == (7, 14, 0)
    latest = season("2026-12", state="preparation")
    assert history.cwl.sync(CLAN, latest, [])[1] == []
    assert history.cwl.sync(CLAN, group, wars) == (None, [], {})
    assert history.cwl.last_confirmed_current(CLAN) == "season:2026-12"
    assert len(history.cwl_archived(CLAN)) == 7


def test_contradictory_group_and_truncated_final_snapshot(tmp_path):
    history = WarHistory(str(tmp_path / "wars.db"))
    first = war("#G", "20261101T120000Z", "inWar")
    group = season("2026-11", tags=["#G"])
    assert history.cwl.sync(CLAN, {**group, "clans": [{"tag": OTHER}]}, []) == (None, [], {})
    assert history.cwl.sync(CLAN, season("2026-11", tags=["#G", "#G"]), []) == (None, [], {})
    history.cwl.sync(CLAN, group, [first])
    truncated = {**first, "state": "warEnded", "opponent": {"tag": CLAN}}
    assert history.cwl.sync(CLAN, group, [truncated])[1][0]["state"] == "inWar"
    assert history.cwl.sync(CLAN, group, [{**first, "state": "warEnded"}])[1][0]["state"] == "warEnded"


def test_full_group_membership_and_single_assignment_per_round(tmp_path):
    history = WarHistory(str(tmp_path / "wars.db"))
    group = season("2026-11", tags=["#G"])
    group["clans"] = [{"tag": tag} for tag in [CLAN, "#Y", "#J", "#C", "#U", "#V", "#L", "#Q"]]
    history.cwl.sync(CLAN, group, [war("#G", "20261101T120000Z")])
    group["clans"].reverse()
    assert history.cwl.sync(CLAN, group, [])[0] == "season:2026-11"
    group["rounds"][0]["warTags"].append("#R")
    assert history.cwl.sync(CLAN, group, [war("#R", "20261102T120000Z")]) == (None, [], {})
    group["clans"][0] = {"tag": "#9"}
    assert history.cwl.sync(CLAN, group, []) == (None, [], {})


def test_player_archive_observes_only_requested_api_month(tmp_path):
    store = WarHistory(str(tmp_path / "history.db")).cwl
    for month, tag, stars in (("2026-11-01", "#A", 2), ("2026-12-01", "#B", 3)):
        store.sync(CLAN, season(month, tags=[tag]), [war(tag, month, stars=stars)])
    assert store.observed_stars(CLAN, "2026-11", PLAYER) == {
        "season": "2026-11", "observedRounds": 1, "observedStars": 2}
    assert store.observed_stars(CLAN, "2026-10", PLAYER)["observedStars"] is None


def test_missing_scores_do_not_overwrite_complete_enemy_snapshot(tmp_path):
    history = WarHistory(str(tmp_path / "wars.db"))
    group = season("2026-11", tags=["#G"])
    complete = {"_warTag": "#G", "state": "warEnded", "startTime": "20261101T120000Z",
                "clan": {"tag": "#Y", "stars": 30, "destructionPercentage": 90},
                "opponent": {"tag": "#Q", "stars": 28, "destructionPercentage": 80}}
    history.cwl.sync(CLAN, group, [complete])
    broken = {**complete, "opponent": {"tag": "#Q"}}
    _, records, _ = history.cwl.sync(CLAN, group, [broken])
    assert records[0]["opponent"]["stars"] == 28
    assert records[0]["opponent"]["destructionPercentage"] == 80
