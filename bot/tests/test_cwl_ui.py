from app.ui import format_cwl_message
from app.views import cwl_screen


def test_cwl_view_uses_observed_results_and_warns():
    msg = format_cwl_message({"state": "inWar", "scheduledRounds": 7, "observedRounds": 1,
        "wins": 1, "draws": 0, "losses": 0,
        "rounds": [{"enemy": "Opp", "result": "win", "stars": 36,
                    "enemyStars": 30, "startTime": "20261105T120000Z"}]})
    assert "Opp" in msg
    assert "36 : 30" in msg
    assert "не официальная таблица" in msg


def test_current_player_progress_and_past_seasons_have_separate_screens():
    payload = {"state": "inWar", "partial": True,
               "playerProgress": {"#P": {"name": "<player>", "stars": 4, "playedRounds": 2,
                                         "starsToEight": 4, "missedAttacks": 1}},
               "pastSeasons": [{"season": "2026-11", "rounds": 7, "stars": 120}]}
    players, keyboard = cwl_screen(payload, view="players")
    assert "Звёзды текущей ЛВК: ≥4/8" in players
    assert "сыграно ≥2" in players and "пропуски ≥1" in players
    assert "&lt;player&gt;" in players and "2026-11" not in players
    assert "Дополнительные медали распределяет руководство." in players
    assert any(button.callback_data == "cwl:history:0" for row in keyboard.inline_keyboard for button in row)
    history, _ = cwl_screen(payload, view="history")
    assert "2026-11" in history and "&lt;player&gt;" not in history
