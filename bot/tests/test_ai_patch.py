from unittest.mock import AsyncMock

import pytest

from app.ai_facts import render
from app.ai_analytics import topic
from app.game_terms import definition, normalize
from test_ai_analytics import ask, ROSTER


def source(roster=ROSTER):
    async def read(path):
        if path == "/clan":
            return roster
        if path.startswith("/next-war"):
            return {
                "clanRanking": [
                    dict(
                        m,
                        townHallLevel=19,
                        expLevel=235,
                        league="Legend III",
                        warStars=1451,
                        history={
                            "wars": 5,
                            "attacksUsed": 7,
                            "attacksPossible": 10,
                            "qualityPct": 47.1,
                        },
                        cwlHistory={
                            "wars": 7,
                            "attacksUsed": 6,
                            "attacksPossible": 7,
                            "qualityPct": 94.4,
                        },
                        cwlCurrent={
                            "seasonId": "season:test",
                            "stars": 0,
                            "playedRounds": 0,
                        },
                    )
                    for m in roster["memberList"]
                ]
            }
        return {}

    return read


def test_profile_synonyms_and_independent_periods():
    replies = [
        render(ask(q, source()).data)
        for q in (
            "Кто такой Alex?",
            "Дай статистику по Alex",
            "Дай статистику по игроку Alex",
        )
    ]
    assert len(set(replies)) == 1
    for part in (
        "TH 19",
        "опыт 235",
        "1451",
        "7/10",
        "47.1%",
        "6/7",
        "94.4%",
        "0 звёзд",
    ):
        assert part in replies[0]
    assert ask("А по игроку Lex?", source(), previous={"tags": ["#AB"]}).state[
        "tags"
    ] == ["#BB"]
    assert ask("Расскажи про меня", source(), tags=("#BB",)).state["tags"] == ["#BB"]
    assert ask("Сравни LEX и Alex по КВ", source()).state["tags"] == ["#AB", "#BB"]
    assert (
        "не найден"
        in ask("Дай статистику по Nobody", source(), previous={"tags": ["#BB"]}).reply
    )


def test_mexico_is_a_clan_name_and_duplicates_require_selection():
    roster = {"memberList": [{"name": "mexico", "tag": "#AA"}]}
    assert ask("Ты знаешь MEXICO?", source(roster)).state["tags"] == ["#AA"]
    roster["memberList"].append({"name": "Mexico", "tag": "#BB"})
    assert len(ask("Ты знаешь mexico?", source(roster)).choices) == 2


def test_regular_war_does_not_substitute_cwl_or_exceed_team_limit():
    backend = AsyncMock(
        return_value={
            "state": "inWar",
            "teamSize": 5,
            "clan": {"tag": "#AB", "name": "Дом", "stars": 18},
            "opponent": {"tag": "#ZZ", "name": "Соперник", "stars": 12},
            "endTime": "20261203T110000.000Z",
        }
    )
    text = render(ask("Как идёт война?", backend).data)
    backend.assert_awaited_once_with("/war?regular_only=true")
    assert "Дом — Соперник: нет данных — 12" in text and "11:00 UTC" in text
    assert "нет" in render(
        ask(
            "Текущая КВ: соперник, счёт, время",
            AsyncMock(return_value={"state": "notInWar"}),
        ).data
    )


@pytest.mark.parametrize(
    "word,meaning",
    [
        ("CW", "клановая война"),
        ("ЛВК", "Лига войн кланов"),
        ("TH", "ратуша"),
        ("трипл", "три звезды"),
    ],
)
def test_glossary(word, meaning):
    assert meaning in definition(normalize(f"Что такое {word}?"))


def test_rating_explanation_public():
    assert topic("из чего составляется рейтинг?") == "rating"


def test_impossible_quality_and_stars_are_unavailable():
    text = render({"source": "selection", "players": [{"name": "Alex",
        "history": {"wars": 1, "attacksUsed": 0, "attacksPossible": 2, "qualityPct": 95},
        "cwlCurrent": {"seasonId": "season:test", "playedRounds": 1, "stars": 7}}]})
    assert "95%" not in text and "7 звёзд" not in text
    assert "Расчётное качество: нет данных." in text


def test_mode_switch_keeps_both_compared_players():
    state = ask("Сравни Alex и LEX по КВ", source()).state
    result = ask("А по ЛВК?", source(), previous=state)
    assert result.state["mode"] == "cwl"
    assert set(result.state["tags"]) == set(state["tags"]) == {"#AB", "#BB"}
