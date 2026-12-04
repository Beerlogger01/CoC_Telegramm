import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.settings import Settings, settings
from app.speech import SpeechClient, SpeechError
from test_ai_chat import configured_harness, drain, start
from ui_harness import GROUP, OWNER


def test_no_download_disabled_and_size_checked_before_transcription():
    async def run():
        client = SpeechClient(Settings())
        clip = SimpleNamespace(file_size=200, duration=5, get_file=AsyncMock())
        with pytest.raises(SpeechError):
            await client.transcribe(clip)
        client.settings.ai_enabled = True
        client.settings.ai_voice_enabled = True
        clip.duration = 61
        with pytest.raises(SpeechError):
            await client.transcribe(clip)
        clip.get_file.assert_not_awaited()
        clip.duration = 2
        content = SimpleNamespace(
            file_size=200,
            download_as_bytearray=AsyncMock(return_value=bytearray(b"OggSdemo")),
        )
        clip.get_file.return_value = content
        client.request = AsyncMock(return_value=b'{"text":"LEX"}')
        assert await client.transcribe(clip) == "LEX"
        client.request.assert_awaited_once_with(
            "transcribe", b"OggSdemo", "audio/ogg", 16384
        )

    asyncio.run(run())


async def voice(h):
    value = {
        "message_id": h.update_id + 1,
        "date": 1700000000,
        "chat": {"type": "supergroup", "id": GROUP},
        "from": {"id": h.user, "is_bot": False, "first_name": "Voice"},
        "voice": {
            "file_id": "fixture",
            "file_unique_id": "test",
            "duration": 3,
            "file_size": 1024,
        },
    }
    return await h.process({"message": value})


def test_voice_is_session_scoped_and_uses_same_fact_pipeline(monkeypatch, tmp_path):
    async def run():
        h = configured_harness(
            monkeypatch,
            tmp_path,
            AsyncMock(side_effect=AssertionError("local calculation")),
        )
        monkeypatch.setattr(settings, "ai_voice_enabled", True)
        await h.initialize()
        try:
            ai = h.app.bot_data["ai"]
            ai.speech.transcribe = AsyncMock(
                side_effect=["Сколько руды Ледяная стрела 1–3?", "Выключись."]
            )
            h.chat = GROUP
            await voice(h)
            ai.speech.transcribe.assert_not_awaited()
            await start(h)
            h.user = OWNER + 1
            await voice(h)
            ai.speech.transcribe.assert_not_awaited()
            h.user = OWNER
            await voice(h)
            await drain(h)
            assert "360 блестящей" in h.sends()[-1]["text"]
            await voice(h)
            await drain(h)
            assert not ai.sessions and "завершён" in h.sends()[-1]["text"]
        finally:
            await h.shutdown()

    asyncio.run(run())


def test_stop_cancels_pending_asr_and_no_stale_response(monkeypatch, tmp_path):
    async def run():
        entered, cancelled = asyncio.Event(), asyncio.Event()

        async def hold(_):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        h = configured_harness(
            monkeypatch,
            tmp_path,
            AsyncMock(side_effect=AssertionError("no text inference")),
        )
        monkeypatch.setattr(settings, "ai_voice_enabled", True)
        await h.initialize()
        try:
            h.chat = GROUP
            await start(h)
            ai = h.app.bot_data["ai"]
            ai.speech.transcribe = hold
            await voice(h)
            await asyncio.wait_for(entered.wait(), 2)
            await h.text("/ai off")
            await asyncio.wait_for(cancelled.wait(), 2)
            await start(h)
            assert not next(iter(ai.sessions.values())).history
        finally:
            await h.shutdown()

    asyncio.run(run())


def test_tts_preserves_text_and_moves_exit_to_the_voice_message(monkeypatch, tmp_path):
    async def run():
        h = configured_harness(
            monkeypatch,
            tmp_path,
            AsyncMock(side_effect=AssertionError("local calculation")),
        )
        monkeypatch.setattr(settings, "ai_voice_enabled", True)
        monkeypatch.setattr(settings, "ai_tts_enabled", True)
        await h.initialize()
        try:
            h.chat = GROUP
            await start(h)
            ai = h.app.bot_data["ai"]
            ai.speech.transcribe = AsyncMock(
                return_value="Сколько руды Ледяная стрела 1–3?"
            )
            ai.speech.speak = AsyncMock(return_value=b"OggSfixture")
            await voice(h)
            await drain(h)
            assert "360 блестящей" in ai.speech.speak.await_args.args[0]
            text = next(
                v
                for (c, _), v in h.request.messages.items()
                if c == GROUP and "360 блестящей" in v.get("text", "")
            )
            assert not text.get("reply_markup")
            current = ai.sessions[(GROUP, OWNER)].control
            assert current.voice and current.reply_markup.inline_keyboard[0][
                0
            ].callback_data.startswith("ai-end:")
        finally:
            await h.shutdown()

    asyncio.run(run())
