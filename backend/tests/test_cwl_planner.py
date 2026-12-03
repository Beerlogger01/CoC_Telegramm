import asyncio

import httpx
from fastapi import FastAPI

from app.cache import TTLCache
from app.cwl_planner import SIZE, build_plan, estimate, lineup, player, strongest
from app.cwl_planner_routes import router
from app.settings import settings

ALPHABET = "0289PYLQGRJCUV"
CLAN = "#PPP"
ENEMY = "#QQQ"
WAR = "#YYY"


def members(town_halls, prefix):
    return [{"tag": f"#{prefix}{ALPHABET[i // len(ALPHABET)]}{ALPHABET[i % len(ALPHABET)]}",
             "name": f"Player {prefix}{i}", "townHallLevel": th} for i, th in enumerate(town_halls)]


def group_for(own, enemies, *, first_war=WAR):
    return {"season": "2026-12", "seasonId": "season:2026-12", "state": "preparation",
            "clans": [{"tag": CLAN, "name": "Clan", "members": own}, *enemies],
            "registeredMembers": own,
            "rounds": [{"warTags": [first_war]}, *[{"warTags": ["#0"]}] * 6]}


def clan(members_, *, tag=ENEMY):
    return {"tag": tag, "name": "Enemy", "members": members_}


def war(own, enemy, *, phase="preparation", number=1, **fields):
    return {"_warTag": WAR, "_round": number, "state": phase, "teamSize": 15, "attacksPerMember": 1,
            "startTime": f"202612{number:02}T000000.000Z", "clan": clan(own, tag=CLAN), "opponent": clan(enemy), **fields}


def plan(group, wars=(), *, profiles=None, history=(), public=None, readiness=None, instructions=None):
    return build_plan(group, list(wars), CLAN, profiles or {}, list(history), public or {}, readiness or {}, instructions or {})


def test_eight_clans_seven_rounds_and_pessimistic_then_published_enemy():
    own = members([18, 17] + [16] * 16, "P")
    rivals = members([12] * 8 + [18, 17] + [13] * 14, "Q")
    other_clans = [clan(members([14] * 15, tag), tag="#C" + tag) for tag in "0289PY"]
    group = group_for(own, [clan(rivals), *other_clans])
    before = plan(group, [war(own[:15], [])])
    actual = plan(group, [war(own[:15], rivals[:15])])
    assert len(before["standings"]) == 8
    assert len(before["rounds"]) == 7 and before["totalSlots"] == 105
    assert before["usedOrPlannedSlots"] == 105
    assert before["projectedPlace"] is not None
    first = before["rounds"][0]
    assert first["confirmedSchedule"] and first["mutable"]
    assert first["enemySource"] == "registered"
    assert sum(first["enemyTownHalls"].values()) == 15
    assert first["enemyTownHalls"] == {18: 1, 17: 1, 13: 13}
    assert actual["rounds"][0]["enemySource"] == "confirmed"
    assert {p["tag"] for p in actual["rounds"][0]["enemyLineup"]} == {p["tag"] for p in rivals[:15]}
    assert first["expectedStars"] != actual["rounds"][0]["expectedStars"]
    assert not before["rounds"][1]["confirmedSchedule"]
    assert before == plan({**group, "clans": list(reversed(group["clans"]))}, [war(own[:15], [])])


def test_registration_limits_scenario_fallback_and_unsupported_size():
    own = members([17] * 13, "P")
    rejected = members([19] * 5, "L")
    group = group_for(own, [clan([])])
    rival = members([18, 17, 15, 15], "Q")
    snapshot = plan(group, [war(own, [])], public={ENEMY: rival},
                    profiles={p["tag"]: p for p in rejected},
                    instructions={1: {rejected[0]["tag"]: "required"}})
    first = snapshot["rounds"][0]
    assert {p["tag"] for p in first["lineup"]} == {p["tag"] for p in own}
    assert first["blockedRequired"] == [rejected[0]["tag"]]
    assert first["enemySource"] == "public_clan" and first["enemyUnknown"] == 11
    assert first["risk"] == "incomplete"
    assert plan(group, [war(own, [])])["rounds"][0]["enemySource"] == "unavailable"
    assert plan(group, [war(own, [], teamSize=30)])["status"] == "unsupported_size"
    partial = plan(group_for([], [clan([])]), [war(own, [])])
    assert not partial["registrationKnown"] and len(partial["rounds"][0]["lineup"]) == 13


def test_rotation_preserves_top_targets_and_skips_a_strong_opponent():
    own_members = members([18, 17] + [16] * 13 + [15] * 5, "P")
    own = [player(p, {}, {}) for p in own_members]
    strong_enemies = [player(p, {}, {}, enemy=True) for p in members([18] * 15, "J")]
    weak_enemies = [player(p, {}, {}, enemy=True) for p in members([18, 17] + [12] * 13, "Q")]
    threshold = own[-1].tag
    progress = {p.tag: 8 for p in own}
    progress[threshold] = 6
    baseline = estimate(strongest(own)[:SIZE], weak_enemies)
    rotated, model, why = lineup(own, weak_enemies, set(), set(), progress, {})
    assert len(rotated) == 15 and why[threshold] == "rotation"
    assert {p.tag for p in own[:2]} <= set(why)
    assert model[0] >= baseline[0] - 0.7 and model[0] > model[1] + 3
    assert progress[threshold] + model[2][threshold] >= 8
    assert threshold not in lineup(own, strong_enemies, set(), set(), progress, {})[2]


def test_round_decisions_and_live_stars_do_not_cross_round_or_season():
    own = members([16] * 19, "P")
    rivals = members([18] * 15, "Q")
    current = [{**own[0], "attacks": [{"defenderTag": rivals[0]["tag"], "stars": 2}]}, *own[1:15]]
    other = clan(members([16] * 15, "G"), tag="#GGG")
    ready_out, excluded, required, preferred = (p["tag"] for p in own[13:17])
    group = group_for(own, [clan(rivals), other])
    rules = {2: {excluded: "out", required: "required", preferred: "preferred"}}
    result = plan(group, [war(current, rivals, phase="inWar")], readiness={2: {ready_out: "out"}},
                  instructions=rules, history=[war(current, rivals, phase="warEnded", number=7)])
    first, second = result["rounds"][:2]
    tags = {p["tag"]: p["reason"] for p in second["lineup"]}
    assert result["nextRound"] == 2 and not first["mutable"]
    assert {p["tag"] for p in first["lineup"]} == {p["tag"] for p in current}
    assert ready_out not in tags and excluded not in tags
    assert tags[required] == "required" and tags[preferred] == "preferred"
    reward = next(p for p in result["rewards"] if p["tag"] == own[0]["tag"])
    assert (reward["stars"], reward["starsToEight"], reward["playedRounds"]) == (2, 6, 1)


def test_six_clan_group_has_five_rounds():
    own = members([16] * 15, "P")
    enemies = [clan(members([16] * 15, tag), tag="#C" + tag) for tag in "0289Y"]
    result = plan(group_for(own, enemies))
    assert len(result["rounds"]) == 5 and result["totalSlots"] == 75


def test_planner_http_cwl_routes_and_overrides(monkeypatch):
    own = members([16] * 17, "P")
    rivals = members([15] * 16, "Q")
    group = group_for(own, [clan(rivals)])
    requests = []

    def coc_api(request):
        path = request.url.path
        requests.append(path)
        if path.endswith("/leaguegroup"):
            return httpx.Response(200, json=group)
        if path.endswith(f"/wars/{WAR}"):
            return httpx.Response(200, json=war(own[:15], []))
        if path.startswith("/players/"):
            return httpx.Response(200, json={"warPreference": "in"})
        return httpx.Response(404)

    async def scenario():
        app = FastAPI()
        app.include_router(router)
        app.state.redis = TTLCache()
        app.state.history = None
        async with httpx.AsyncClient(transport=httpx.MockTransport(coc_api)) as app.state.http_client:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local") as client:
                path = "/cwl/planner"
                baseline = (await client.get(path)).json()
                number = baseline["nextRound"]
                revision = {"season": "season:2026-12", "instructions": {str(number): {own[0]["tag"]: "out"}}}
                changed = (await client.post(path + "/evaluate", json=revision)).json()
                assert baseline["status"] == "ok" and changed["status"] == "ok"
                assert own[0]["tag"] not in {p["tag"] for p in changed["rounds"][0]["lineup"]}
                assert baseline == (await client.get(path)).json()
                response = await client.post(path + "/evaluate", json={**revision, "season": "season:2026-11"})
                assert response.status_code == 409
                response = await client.post(path + "/evaluate", json={"instructions": {"99": {own[0]["tag"]: "out"}}})
                assert response.status_code == 422
        assert requests.count(f"/clans/{CLAN}/currentwar/leaguegroup") == 1
        assert requests.count(f"/clanwarleagues/wars/{WAR}") == 1

    monkeypatch.setattr(settings, "coc_api_base", "https://coc.invalid")
    monkeypatch.setattr(settings, "coc_clan_tag", CLAN)
    asyncio.run(scenario())


def test_missing_published_round_never_becomes_an_available_slot_or_zero_reward():
    own = members([17] * SIZE, "P")
    rivals = members([16] * SIZE, "Q")
    group = group_for(own, [clan(rivals)])
    result = plan(group)
    first = result["rounds"][0]
    assert first["state"] == "unavailable" and not first["mutable"]
    assert result["nextRound"] == 2 and result["usedOrPlannedSlots"] == 90
    assert result["projectedPlace"] is None
    assert all(r["partial"] and r["starsToEight"] is None and r["projectedFullReward"] is None
               for r in result["rewards"])


def test_later_opportunities_consider_opponent_and_locked_places():
    from app.cwl_planner import future_stars

    pool = [player(member, {}, {}) for member in members([17] * SIZE + [16], "P")]
    backup = pool[-1].tag
    easy = [player(member, {}, {}, enemy=True) for member in members([12] * SIZE, "J")]
    difficult = [player(member, {}, {}, enemy=True) for member in members([18] * SIZE, "J")]
    assert future_stars(pool, easy, set(), set(), set())[backup] > 2
    assert backup not in future_stars(pool, difficult, set(), set(), set())
    assert backup not in future_stars(pool, easy, {p.tag for p in pool[:SIZE]}, set(), set())
    assert backup in future_stars(pool, difficult, {backup}, set(), set())


def test_missing_attack_details_do_not_penalize_player_discipline():
    from app.cwl_planner import attack_evidence

    own = members([17] * SIZE, "P")
    rivals = members([17] * SIZE, "J")
    own[0]["attacks"] = [{"defenderTag": rivals[0]["tag"], "stars": 2}]
    battle = war(own, rivals, phase="warEnded")
    battle["clan"]["attacks"] = SIZE
    results = attack_evidence([battle], CLAN)
    assert results[own[0]["tag"]]["used"] == results[own[0]["tag"]]["possible"] == 1
    assert results[own[1]["tag"]]["possible"] == 0


def test_a_rate_limit_stops_further_profile_enrichment(monkeypatch):
    from app import cwl_planner_routes as routes

    group = group_for(members([18] * 40, "P"), [clan(members([18] * 25, "Q"))])
    requests = []

    async def current(*args, **kwargs):
        return group, []

    async def rate_limited(_client, _cache, tag):
        requests.append(tag)
        await asyncio.sleep(0)
        raise routes.coc.RateLimitError("quota exhausted")

    monkeypatch.setattr(routes.coc, "get_current_cwl", current)
    monkeypatch.setattr(routes.coc, "get_player", rate_limited)
    group_result, _, profiles, _, _ = asyncio.run(routes._load_inputs(None, TTLCache(), None, CLAN))
    assert group_result["seasonId"] == group["seasonId"] and not profiles
    assert 1 <= len(requests) <= 4


def test_defense_uses_best_equal_th_hit_per_base_and_war():
    from app.cwl_planner import attack_evidence, attack_value

    defenders = members([17] * SIZE, "P")
    rivals = members([17, 17, 18] + [17] * 12, "Q")
    protected, untested = defenders[:2]
    for rival, stars in zip(rivals, [0, 1, 3]):
        rival["attacks"] = [{"defenderTag": protected["tag"], "stars": stars}]
    past = war(defenders, rivals, phase="warEnded")
    evidence = attack_evidence([past, past], CLAN)
    base = player(protected, {}, evidence)
    unknown = player(untested, {}, evidence)
    assert base.comparable_defenses == 1 and unknown.comparable_defenses == 0
    assert evidence[base.tag]["starsConceded"] == 1
    attacker = player(rivals[0], {}, {}, enemy=True)
    assert attack_value(attacker, base) < attack_value(attacker, unknown)


def test_live_cleanup_improves_existing_best_without_double_counting():
    from app.cwl_planner import side_estimate
    own, rivals = members([18]*15, "P"), members([16]*15, "Q")
    # Two attackers hit the same base. All other bases except one have triples.
    hits = [{"defenderTag": p["tag"], "stars": 3} for p in rivals[:-2]]
    hits.append({"defenderTag": rivals[-2]["tag"], "stars": 1})
    team = [player(m, {}, {}) for m in own]
    defenders = [player(m, {}, {}) for m in rivals]
    # One base still untouched, one with a one-star. Leave two attackers available.
    actual = clan([{**m, "attacks": [h]} for m,h in zip(own,hits[1:])])
    targets = []
    total, predictions = side_estimate(team, defenders[1:], actual, targets)
    assert sum(t["best"] for t in targets) == 1
    assert len(targets) == len(predictions) == 2
    assert 41 < total < 42
    assert len({t["targetTag"] for t in targets}) == 2


def test_replay_deduplicates_and_requires_completed_wars_with_lineups():
    from app.cwl_planner import replay, scouting
    own, rivals = members([16]*15, "P"), members([16]*15, "Q")
    first = war(own, rivals, phase="warEnded", endTime="20261201T230000.000Z")
    first["clan"].update(stars=33, attacks=15)
    first["opponent"].update(stars=32, attacks=14)
    result = replay([first, first, war(own, rivals)])
    assert result["wars"] == 1 and 0 <= result["starsMAE"] < 45
    assert replay([{**first, "opponent": clan([])}])["starsMAE"] is None
    assert scouting(ENEMY, [first])[0]["used"] == 14


def test_projection_accounts_for_live_rival_war_and_incomplete_details():
    from app.cwl_planner import project_place
    a, b = "#QQQ", "#GGG"
    rivals_a, rivals_b = members([16]*15, "Q"), members([16]*15, "G")
    opponents = {tag: (tag, "registered", [player(m, {}, {}, enemy=True) for m in rows], 15)
                 for tag, rows in ((a, rivals_a), (b, rivals_b))}
    clans = {tag: {} for tag in (CLAN, a, b)}
    own = {a: (30, 29), b: (30, 29)}
    assert project_place(clans, [], CLAN, opponents, own) == 1
    live = {"state": "inWar", "clan": {"tag": a, "stars": 45, "attacks": 15,
            "members": [{**m, "attacks": [{"defenderTag": d["tag"], "stars": 3}]}
                        for m, d in zip(rivals_a, rivals_b)]},
            "opponent": {"tag": b, "stars": 0, "attacks": 15,
            "members": [{**m, "attacks": [{"defenderTag": d["tag"], "stars": 0}]}
                        for m, d in zip(rivals_b, rivals_a)]}}
    assert project_place(clans, [live], CLAN, opponents, own) == 2
    live["clan"]["attacks"] = 14
    assert project_place(clans, [live], CLAN, opponents, own) is None


def test_replay_reports_baseline_and_skipped_wars():
    from app.cwl_planner import replay
    own, rivals = members([16]*15, "P"), members([16]*15, "Q")
    first = war(own, rivals, phase="warEnded", endTime="20261201T230000.000Z")
    first["clan"]["stars"], first["opponent"]["stars"] = 35, 25
    second = war(own, [], phase="warEnded", number=2, endTime="20261202T230000.000Z", _warTag="#GGG")
    data = replay([first, second], clan_tag=CLAN)
    assert data["wars"] == data["skippedWars"] == 1
    assert data["baselineStarsMAE"] == 5 and data["baselineMarginMAE"] == 10
