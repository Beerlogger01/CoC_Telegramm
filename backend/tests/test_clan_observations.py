from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from app.clan_observations import growth, battle_observations
from app.progress import ProgressStore


def test_growth_uses_real_samples_in_requested_window(tmp_path):
    store = ProgressStore(str(tmp_path / "progress.db"))
    now = datetime.now(timezone.utc)
    for days, tag, xp in [(31, "#A", 1), (6, "#A", 50), (3, "#B", 99), (0, "#A", 52)]:
        store.record({"tag": tag, "expLevel": xp}, now=now - timedelta(days=days))
    result = growth(store.path, ["#A", "#B"], 30)
    assert len(result) == 1
    assert result[0]["samples"] == 2 and result[0]["delta"] == {"expLevel": 2}


def test_battles_attribute_equal_th_hits_only_in_completed_own_wars():
    own = {
        "tag": "#CLAN",
        "members": [
            {
                "tag": "#A",
                "townhallLevel": 16,
                "attacks": [
                    {"defenderTag": "#B", "stars": 2},
                    {"defenderTag": "#C", "stars": 3},
                ],
            }
        ],
    }
    enemy = {
        "tag": "#ENEMY",
        "members": [
            {"tag": "#B", "townhallLevel": 16},
            {"tag": "#C", "townhallLevel": 12},
        ],
    }
    wars = [
        {"state": "warEnded", "opponent": own, "clan": enemy, "endTime": "day2"},
        {"state": "inWar", "clan": own, "opponent": enemy},
        {"state": "warEnded", "clan": enemy, "opponent": {"tag": "#OTHER"}},
    ]
    result = battle_observations(SimpleNamespace(completed=lambda n: wars), "#CLAN")
    assert (
        result["completedWars"] == 1 and result["recent"][0]["clan"]["tag"] == "#CLAN"
    )
    assert result["equalTHAttacks"] == {"#A": {"samples": 1, "averageStars": 2}}


def test_mode_and_th_filter_use_town_hall_at_the_battle():
    def war(mode, th, stars):
        own = {"tag": "#CLAN", "members": [{"tag": "#A", "townHallLevel": th,
               "attacks": [{"defenderTag": "#B", "stars": stars}]}]}
        enemy = {"tag": "#OTHER", "members": [{"tag": "#B", "townHallLevel": th,
                 "attacks": [{"defenderTag": "#A", "stars": stars}]}]}
        return {"_warKind": mode, "state": "warEnded", "clan": own, "opponent": enemy}

    history = SimpleNamespace(completed=lambda n: [war("war", 18, 1), war("war", 17, 3), war("cwl", 18, 3)])
    result = battle_observations(history, "#CLAN", "war", 18)
    assert result["mode"] == "war" and result["observedTH"] == 18
    assert result["equalTHAttacks"]["#A"] == {"samples": 1, "averageStars": 1}
    assert result["defense"]["#A"]["defenseIndex"] == 66.7
    assert result["defense"]["#A"]["equalTHAttacks"] == 1


def test_recent_attack_log_separates_modes_keeps_unknown_fields_and_limits_output():
    from app.clan_observations import player_attack_log

    own = {"tag": "#CLAN", "members": [{"tag": "#AB", "townhallLevel": 17,
           "attacks": [{"defenderTag": "#DD", "stars": 2, "order": 1},
                       {"defenderTag": "#EE", "order": 5}]}]}
    enemy = {"tag": "#ENEMY", "members": [{"tag": "#DD", "townhallLevel": 18}]}
    wars = [{"state": "warEnded", "opponent": own, "clan": enemy,
             "_warKind": "cwl", "_seasonId": "s1", "endTime": str(i)} for i in range(10, 0, -1)]
    wars.append({"state": "warEnded", "clan": own, "opponent": enemy, "_warKind": "war"})
    observed = player_attack_log(SimpleNamespace(completed=lambda n: wars), "#CLAN", "#AB", "cwl")
    assert observed["recordedAttacks"] == 20 and observed["warsWithPlayer"] == 10
    assert len(observed["recentAttacks"]) == 12
    first, second = observed["recentAttacks"][:2]
    assert first["order"] == 5 and first["stars"] is None and first["defenderTH"] is None
    assert second["stars"] == 2 and second["defenderTH"] == 18 and second["seasonId"] == "s1"


def test_three_observed_losses_exclude_wins_and_ties_before_limit():
    def war(stars, damage):
        return {"state": "warEnded", "clan": {"tag": "#CLAN", "stars": stars, "destructionPercentage": damage},
                "opponent": {"tag": "#ENEMY", "stars": 12, "destructionPercentage": 70}}
    history = SimpleNamespace(completed=lambda n: [war(13, 30), war(12, 70), war(12, 69), war(11, 80)])
    report = battle_observations(history, "#CLAN", losses=True)
    assert [r["clan"]["stars"] for r in report["recent"]] == [12, 11]


def test_previous_calendar_month_filters_mode_and_completion_date(monkeypatch):
    import asyncio
    from datetime import datetime, timedelta, timezone
    from app.main import previous_month, settings
    monkeypatch.setattr(settings, "coc_clan_tag", "#PPP")
    first = datetime.now(timezone.utc).date().replace(day=1)
    day = first - timedelta(days=1)
    def war(mode, end):
        return {"_warKind": mode, "state": "warEnded", "endTime": end.strftime("%Y%m%dT120000.000Z"),
                "clan": {"tag": "#PPP", "members": [{"tag": "#YYY", "attacks": [{"stars": 2}]}]},
                "opponent": {"tag": "#QQQ"}}
    wars = [war("war", day), war("cwl", day), war("war", first)]
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(history=SimpleNamespace(completed=lambda n: wars))))
    report = asyncio.run(previous_month(request, "war"))
    assert report["month"] == day.strftime("%Y-%m")
    assert report["players"]["#YYY"]["wars"] == 1
    assert report["players"]["#YYY"]["stars"] == 2
