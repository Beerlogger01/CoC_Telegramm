from pathlib import Path
from app.views import WELCOME, welcome_text


def test_welcome_message_uses_html_without_repeated_pinning():
    code = (Path(__file__).parents[1] / "app" / "bot.py").read_text()
    for previous in WELCOME:
        text, chosen = welcome_text("Player", "Lex<&>", "#ABC", previous)
        assert chosen != previous
        assert "Lex&lt;&amp;&gt;" in text and "<code>#ABC</code>" in text
    assert "pin_chat_message(" not in code
    assert "unpin_chat_message(" not in code


def test_start_uses_real_bot_username_not_placeholder():
    code = (Path(__file__).parents[1] / "app" / "bot.py").read_text()
    assert "@bot_username" not in code
    assert "@{context.bot.username}" in code


def test_new_greeting_is_used_and_escapes_player_name(monkeypatch):
    from app.phrases import WELCOME as phrases
    import app.views as views

    monkeypatch.setattr(views.random, "choice", lambda choices: choices[-1])
    text, chosen = welcome_text("<a href='tg://user?id=1'>Игрок</a>", "<Игрок>", "#P0")
    assert chosen == phrases[-1]
    assert "забыл проверить крепость" in text
    assert "&lt;Игрок&gt;" in text
