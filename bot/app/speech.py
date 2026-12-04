"""Private LAN speech transport. Audio lives in bounded memory only."""

import asyncio
import base64
import json

import httpx
from telegram.error import TelegramError

MAX_AUDIO = 2 * 1024 * 1024
MAX_SECONDS = 60


class SpeechError(Exception):
    pass


class SpeechClient:
    def __init__(self, settings):
        self.settings = settings

    async def request(self, route, body, content_type, limit):
        settings = self.settings
        if not settings.ai_enabled or not settings.ai_voice_enabled:
            raise SpeechError("Голосовой ввод выключен.")
        if route == "speech" and not settings.ai_tts_enabled:
            raise SpeechError("Озвучка выключена.")
        try:
            url = httpx.URL(settings.ai_speech_url)
            token = settings.ai_speech_api_key.get_secret_value()
            if (
                url.scheme not in {"https", "http"}
                or not url.host
                or url.userinfo
                or url.query
                or url.fragment
                or not token
            ):
                raise SpeechError("Проверь адрес и ключ локального речевого сервера.")
            url = url.copy_with(path=url.path.rstrip("/") + "/" + route)
            headers = {"Content-Type": content_type, "Authorization": "Bearer " + token}
            if route == "transcribe" and settings.ai_voice_terms.strip():
                headers["X-Speech-Vocabulary"] = base64.b64encode(
                    settings.ai_voice_terms[:500].encode()
                ).decode("ascii")
            async with (
                asyncio.timeout(60),
                httpx.AsyncClient(
                    timeout=httpx.Timeout(60, connect=3),
                    trust_env=False,
                    follow_redirects=False,
                ) as client,
                client.stream(
                    "POST",
                    url,
                    content=body,
                    headers=headers,
                ) as response,
            ):
                if response.status_code == 429:
                    raise SpeechError("Речевой сервер занят. Повтори голосовое позже.")
                if response.status_code != 200:
                    raise SpeechError(
                        "Речевой сервер отклонил запрос. Можно написать текстом."
                    )
                result = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=8192):
                    if len(chunk) + len(result) > limit:
                        raise SpeechError("Слишком большой ответ речевого сервера.")
                    result.extend(chunk)
                return bytes(result)
        except (httpx.HTTPError, httpx.InvalidURL, TimeoutError) as exc:
            raise SpeechError(
                "Речевой сервер недоступен. Можно написать текстом."
            ) from exc

    async def transcribe(self, voice):
        if not self.settings.ai_enabled or not self.settings.ai_voice_enabled:
            raise SpeechError("Голосовой ввод выключен.")
        if not 0 < voice.duration <= MAX_SECONDS or (
            voice.file_size is not None and voice.file_size > MAX_AUDIO
        ):
            raise SpeechError("Отправь голосовое до 60 секунд и 2 МиБ.")
        try:
            async with asyncio.timeout(12):
                file = await voice.get_file()
                size = file.file_size if file.file_size is not None else voice.file_size
                if size is None or not 0 < size <= MAX_AUDIO:
                    raise SpeechError(
                        "Размер голосового не подтверждён или превышает 2 МиБ."
                    )
                audio = await file.download_as_bytearray()
        except (TelegramError, TimeoutError) as exc:
            raise SpeechError("Не удалось получить голосовое из Telegram.") from exc
        if len(audio) > MAX_AUDIO or not audio.startswith(b"OggS"):
            raise SpeechError("Ожидается голосовое Telegram в формате Ogg.")
        data = await self.request("transcribe", bytes(audio), "audio/ogg", 16384)
        try:
            text = json.loads(data)["text"]
        except (KeyError, TypeError, ValueError) as exc:
            raise SpeechError("Сервер не вернул текст.") from exc
        if not isinstance(text, str) or not text.strip() or len(text) > 1500:
            raise SpeechError(
                "Не разобрал голосовое. Попробуй короче или напиши текстом."
            )
        return text.strip()

    async def speak(self, text):
        body = json.dumps({"text": text[:1200]}, ensure_ascii=False).encode()
        audio = await self.request("speech", body, "application/json", MAX_AUDIO)
        if not audio.startswith(b"OggS"):
            raise SpeechError("Речевой сервер не вернул Ogg.")
        return audio
