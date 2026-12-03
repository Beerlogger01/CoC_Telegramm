from app.coc_client import summarize_cwl


def test_cwl_tiebreaker_and_swapped_team_orientation():
    group = {"state": "inWar", "rounds": [{}, {}, {}]}
    clan = {"tag": "#AAA", "name": "Our", "stars": 35, "destructionPercentage": 99.2}
    enemy = {"tag": "#BBB", "name": "Enemy", "stars": 35, "destructionPercentage": 98.0}
    output = summarize_cwl(group, [
        {"startTime": "20261105T120000Z", "state": "warEnded", "clan": enemy, "opponent": clan},
    ], "#AAA")
    assert output["wins"] == 1
    assert output["losses"] == 0
    assert output["rounds"][0]["enemy"] == "Enemy"


def test_cwl_in_progress_is_not_counted_as_win():
    result = summarize_cwl({"state": "inWar", "rounds": [{}]}, [
        {"startTime": "20261105T120000Z", "state": "inWar",
         "clan": {"tag": "#AAA", "stars": 20}, "opponent": {"tag": "#BBB", "stars": 0}},
    ], "#AAA")
    assert result["wins"] == 0


def test_missing_score_never_becomes_a_win_or_confirmed_rank():
    group = {"state": "inWar", "rounds": [{"warTags": ["#G"]}]}
    war = {"_warTag": "#G", "state": "warEnded", "startTime": "1",
           "clan": {"tag": "#P", "stars": 35, "destructionPercentage": 95},
           "opponent": {"tag": "#Y", "destructionPercentage": 90}}
    data = summarize_cwl(group, [war], "#P")
    assert data["rounds"][0]["enemyStars"] is None
    assert data["rounds"][0]["result"] == "unknown"
    assert data["totalStars"] == 35 and data["winBonus"] == 0
    assert data["wins"] == data["losses"] == 0
    assert data["currentPlace"] is None and not data["standingsComplete"]
    assert not data["ownScoreComplete"]
    war["opponent"]["stars"] = 30
    recovered = summarize_cwl(group, [war], "#P")
    assert recovered["currentPlace"] == 1 and recovered["totalStars"] == 45


def test_equal_stars_without_destruction_cannot_confirm_win_bonus():
    data = summarize_cwl({"state": "inWar"}, [
        {"state": "warEnded", "startTime": "1",
         "clan": {"tag": "#P", "stars": 30, "destructionPercentage": 90},
         "opponent": {"tag": "#Y", "stars": 30}},
    ], "#P")
    assert data["rounds"][0]["result"] == "unknown"
    assert data["totalStars"] == 30 and data["currentPlace"] is None
    assert not data["standingsComplete"]
