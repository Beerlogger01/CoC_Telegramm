from app.reasoning import exercise, local_fact, explain_round, round_task


def test_math_before_archive():
    assert "42" in exercise("в лвк 15 игроков. десять сделали триплы, трое взяли по две звезды. сколько осталось?")
    assert "200" in exercise("мы выиграли четыре войны со счётом 40:35. сколько с бонусами?")
    assert "41" in exercise("если мы проиграли 40:41, но у нас выше разрушение?")
    assert "TH19" in local_fact("как прокачать тх25?")
    assert "не раскрывает" in local_fact("какую армию использовал противник?")


def test_live_followup_keeps_round_not_rankings():
    subject = {"subject":"cwl"}
    assert round_task("как у нас сейчас дела на лвк?", {}) == "overview"
    assert round_task("а кто еще не атаковал?", subject) == "unused"
    assert round_task("если все оставшиеся сделают триплы, мы выиграем?",subject) == "ceiling"
    data = {"liveRound":{"own":{"score":37,"maximum":41,"unused":["Lex"]},
                         "enemy":{"name":"Rival","score":39,"maximum":42,"unused":["Someone"]}}}
    assert "41:42" in explain_round(data,"ceiling")
    assert "Lex" in explain_round(data,"unused")


def test_forecast_observation_never_reconstructed_after_start(tmp_path):
    from app.lineup_archive import observe
    from datetime import datetime, timezone
    path = tmp_path / "decisions"
    players = [{"tag":str(i),"name":f"P{i}"} for i in range(15)]
    row = {"state":"preparation", "number":1,"confirmedSchedule":True,"startTime":"20261203T100000.000Z",
           "enemyTag":"#B","lineup":players,"expectedStars":31.5}
    plan = {"seasonId":"s1","rounds":[row]}
    observe(path,"#A",plan,datetime(2026,12,2,tzinfo=timezone.utc))
    row["expectedStars"] = 42
    observe(path,"#A",plan,datetime(2026,12,4,tzinfo=timezone.utc))
    row.update(state="warEnded", actual={str(i):f"P{i}" for i in range(1,16)})
    observe(path,"#A",plan)
    assert row["comparison"] == {"expected":31.5,"absent":["P0"],"added":["P15"]}
    row.pop("comparison")
    observe(path,"#A",{**plan,"seasonId":"s2"})
    assert "comparison" not in row


def test_army_edit_and_equipment_followups():
    import asyncio
    from app.game_knowledge import army
    async def dialogue():
        state = {}
        for q, expected in (("собери армию th19 с шарами и гончими","360 мест"),
                            ("замени пять шаров на миньонов","359 мест"),
                            ("сколько мест осталось?","1 мест"),
                            ("какое снаряжение взять?","Книга вечности")):
            answer,state = await army(q,state,None,None,0,0)
            assert expected in answer
    asyncio.run(dialogue())
