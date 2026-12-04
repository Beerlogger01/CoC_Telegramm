"""Per-user Telegram AI sessions, separate from ordinary bot navigation."""

import asyncio
import logging
import re
import secrets
from contextlib import suppress

import httpx
from app.ai_facts import interpretations, render
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from time import monotonic

from telegram import Message, InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions
from telegram.error import TelegramError

from app.ai_analytics import gather_ai_context
from app.speech import SpeechClient, SpeechError
from app.inference import InferenceClient, InferenceUnavailable
from app.navigation import acknowledge, callback_data, cancel_input_modes, navigator, page_index, screen_key

logger = logging.getLogger(__name__)
STOP_WORDS = {"выключись", "заверши разговор"}
SESSION_TTL = 30 * 60
SESSION_CAPACITY = 128
PAGE_SIZE = 6
UNAVAILABLE = "🤖 AI сейчас недоступен. Попробуй обратиться ещё раз чуть позже."


@dataclass
class Picker:
    text: str
    choices: tuple[tuple[str, str], ...]
    page: int = 0
    search: str = ""


@dataclass
class ChatSession:
    touched: float
    history: deque[tuple[str, str]]
    analytics: dict = field(default_factory=dict)
    task: asyncio.Task | None = None
    pending: tuple | None = None
    brief: bool = False
    control: Message | None = None
    waiting: Message | None = None
    picker: Picker | None = None
    button_id: str = field(default_factory=lambda: secrets.token_hex(8))


class AIChat:
    def __init__(self, settings, backend, bindings_store, plan_loader=None):
        self.settings = settings
        self.backend = backend
        self.bindings_store = bindings_store
        self.plan_loader = plan_loader
        self.inference = InferenceClient(settings)
        self.speech = SpeechClient(settings)
        self.sessions: OrderedDict[tuple, ChatSession] = OrderedDict()
        self.processed_updates = deque(maxlen=512)
        self.request_times: OrderedDict[int, deque[float]] = OrderedDict()
        self.tasks: set[asyncio.Task] = set()
        self.cleanup_tasks: set[asyncio.Task] = set()
        self.answers: deque[tuple[int, int]] = deque(maxlen=256)

    def allows(self, update):
        chat = update.effective_chat
        user = getattr(update, "effective_user", None)
        if not (self.settings.ai_enabled and chat and user) or user.is_bot:
            return False
        if chat.type == "private":
            return self.settings.ai_private_enabled and chat.id == user.id
        return (
            self.settings.ai_group_enabled
            and chat.type in {"group", "supergroup"}
            and chat.id == self.settings.clan_group_id
        )

    def _active(self, key):
        session = self.sessions.get(key)
        if session and session.touched + SESSION_TTL <= monotonic():
            self._stop(key)
            return None
        return session

    def _start(self, key):
        for existing in tuple(self.sessions):
            self._active(existing)
        session = self.sessions.get(key)
        if session is None and len(self.sessions) < SESSION_CAPACITY:
            session = ChatSession(monotonic(), deque(maxlen=self.settings.ai_history_limit))
            self.sessions[key] = session
        if session:
            session.touched = monotonic()
        return session

    def _stop(self, key):
        if session := self.sessions.pop(key, None):
            if session.control:
                cleanup = asyncio.create_task(self._remove_button(session.control))
                self.cleanup_tasks.add(cleanup)
                cleanup.add_done_callback(self.cleanup_tasks.discard)
            if session.task is not None and session.task is not asyncio.current_task():
                session.task.cancel()
            return True
        return False

    async def close(self):
        for key in tuple(self.sessions):
            self._stop(key)
        await asyncio.gather(*self.tasks, *self.cleanup_tasks, return_exceptions=True)

    def is_ai_reply(self, message):
        parent = message.reply_to_message
        return bool(parent and (message.chat_id, parent.message_id) in self.answers)

    async def end_button(self, update):
        key = screen_key(update)
        session = self._active(key)
        if (session and session.control and update.callback_query.message
                and update.callback_query.message.message_id == session.control.message_id
                and update.callback_query.data == "ai-end:" + session.button_id):
            await acknowledge(update)
            self._stop(key)
            await self._reply(update, "AI-чат завершён.")
        else:
            with suppress(TelegramError):
                await update.callback_query.answer(
                    "Эта кнопка устарела или относится к другому чату. Открой /ai.",
                    show_alert=True,
                )

    @staticmethod
    async def _remove_button(message):
        # A navigator panel can have been edited in place into an unrelated menu.
        for screen in navigator.screens.values():
            current = screen.message
            if (current and current.chat_id == message.chat_id
                    and current.message_id == message.message_id and current.reply_markup != message.reply_markup):
                return
        with suppress(TelegramError):
            await message.edit_reply_markup(reply_markup=None)

    async def _reply(self, update, text, *, transient=False, audio=None):
        session = self._active(screen_key(update))
        markup = InlineKeyboardMarkup([[InlineKeyboardButton("Завершить чат", callback_data="ai-end:" + session.button_id)]]) if session else None
        if audio is None:
            result = await update.effective_message.reply_text(
                text, parse_mode=None, reply_markup=markup, link_preview_options=LinkPreviewOptions(is_disabled=True)
            )
        else:
            result = await update.effective_message.reply_voice(audio, reply_markup=markup)
        self.answers.append((result.chat.id, result.message_id))
        if session:
            if transient:
                # Record delivery before any further await (e.g. retiring an old keyboard).
                session.waiting = result
            if self.sessions.get(screen_key(update)) is session:
                old, session.control = session.control, result
                if old and old.message_id != result.message_id:
                    await self._remove_button(old)
            else:
                # The session was closed while Telegram was delivering this message.
                with suppress(TelegramError):
                    await result.delete()
        return result

    async def _panel(self, update, *, active=False, stopped=False, busy=False):
        if busy:
            text = "🤖 Лимит активных чатов достигнут. Попробуй чуть позже."
        elif active:
            text = (
                "🤖 AI-чат начат. Пиши обычными сообщениями. "
                "Чтобы закончить, напиши «выключись» или /ai off."
            )
            if self.settings.ai_voice_enabled:
                text += " Голосовые до 60 секунд распознаются на настроенном речевом сервере."
            if update.effective_chat.type != "private":
                text += " Ответы видны участникам группы."
        elif stopped:
            text = "🤖 AI-чат завершён. История диалога очищена."
        else:
            text = "🤖 AI · Troubley\n\nЗадай вопрос об игре, игроках или статистике клана."
        rows = [[InlineKeyboardButton("Завершить чат", callback_data="ai:stop")]] if active else [
            [InlineKeyboardButton("Начать чат", callback_data="ai:start")]
        ]
        rows.append([InlineKeyboardButton("🏠 Штаб", callback_data="menu_home")])
        panel = await navigator.render(update, text, parse_mode=None, reply_markup=InlineKeyboardMarkup(rows))
        if active and (session := self._active(screen_key(update))):
            old, session.control = session.control, panel
            if old and panel and old.message_id != panel.message_id:
                await self._remove_button(old)

    async def show(self, update, context):
        if not self.allows(update):
            await self._reply(update, "🤖 AI отключён для этого чата.")
            return
        await self._panel(update, active=self._active(screen_key(update)) is not None)

    async def command(self, update, context):
        action = " ".join(context.args or ()).casefold()
        if action == "off":
            self._stop(screen_key(update))
            await self._panel(update, stopped=True)
        elif action in {"", "off"}:
            await self.show(update, context)
        else:
            await self._reply(update, "🤖 /ai — меню AI, /ai off — завершить чат.")

    async def callback(self, update, context):
        await acknowledge(update)
        if not self.allows(update):
            return
        key = screen_key(update)
        action = callback_data(update).split(":")
        if action[1] == "start":
            cancel_input_modes(context)
            started = self._start(key) is not None
            await self._panel(update, active=started, busy=not started)
        elif action[1] == "stop":
            self._stop(key)
            await self._panel(update, stopped=True)
        elif (len(action) == 3 and action[2].isascii() and action[2].isdigit()
              and (session := self._active(key)) and session.picker):
            picker = session.picker
            index = int(action[2])
            session.touched = monotonic()
            if action[1] == "page":
                picker.page = index
                await self._show_picker(update, picker)
            elif action[1] == "pick" and index < len(picker.choices):
                await self._queue(update, context, key, session, picker.choices[index][1])

    async def handle_voice(self, update, context):
        message = update.message
        if not (self.settings.ai_voice_enabled and self.allows(update) and message and message.voice):
            return
        if message.sender_chat or message.forward_origin or any(context.user_data.get(k) for k in ("awaiting_player_token","awaiting_tag")):
            return
        key = screen_key(update)
        if context.user_data.get("draft_screen") == key:
            return
        session = self._active(key)
        if not session or update.update_id in self.processed_updates:
            return
        self.processed_updates.append(update.update_id)
        session.touched = monotonic()
        await self._queue(update,context,key,session,None)

    async def handle_text(self, update, context, *, allow_question=True):
        message = update.message
        if not (self.allows(update) and message and message.text) or message.sender_chat:
            return False
        key = screen_key(update)
        if (session := self._active(key)) is None:
            return False
        update_id = getattr(update, "update_id", None)
        if update_id is not None:
            if update_id in self.processed_updates:
                return True
            if allow_question or message.text.strip().casefold() in STOP_WORDS:
                self.processed_updates.append(update_id)
        question = message.text.strip()
        stop = " ".join(question.casefold().rstrip(".!?…").split())
        if stop in STOP_WORDS:
            self._stop(key)
            await self._reply(update, "🤖 AI-чат завершён. История диалога очищена.")
            return True
        if not allow_question:
            return False
        if not question or question.startswith("/") or message.forward_origin:
            return True
        if stop in {"хера ты запиздел", "нихера ты запиздел", "покороче", "давай короче", "короче давай"}:
            was_brief = session.brief
            session.brief = True
            await self._reply(update, "Уже молчу." if was_brief else "Ладно. Короче.")
            return True
        if stop in {"можно подробнее", "давай подробно", "давай подробнее"}:
            session.brief = False
            if session.history:
                question = "Подробнее поясни свой предыдущий ответ."
        session.touched = monotonic()
        if session.picker and question.casefold().startswith("поиск "):
            session.picker.search = question[6:].strip().casefold()[:80]
            session.picker.page = 0
            await self._show_picker(update, session.picker)
        else:
            await self._queue(update, context, key, session, question[:1500])
        return True

    async def _show_picker(self, update, picker):
        matches = [
            (i, label) for i, (label, tag) in enumerate(picker.choices)
            if picker.search in f"{label} {tag}".casefold()
        ]
        page = picker.page = page_index(picker.page, len(matches), PAGE_SIZE)
        rows = [
            [InlineKeyboardButton(label[:60], callback_data=f"ai:pick:{i}")]
            for i, label in matches[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]
        ]
        pages = []
        if page:
            pages.append(InlineKeyboardButton("←", callback_data=f"ai:page:{page - 1}"))
        if (page + 1) * PAGE_SIZE < len(matches):
            pages.append(InlineKeyboardButton("→", callback_data=f"ai:page:{page + 1}"))
        if pages:
            rows.append(pages)
        rows.append([InlineKeyboardButton("Завершить чат", callback_data="ai:stop")])
        search_hint = "Введи «поиск имя» или «поиск #тег»."
        if not matches:
            search_hint = "Игроки не найдены. " + search_hint
        panel = await navigator.render(update, picker.text + "\n\n" + search_hint, parse_mode=None,
                                       reply_markup=InlineKeyboardMarkup(rows))
        if session := self._active(screen_key(update)):
            old, session.control = session.control, panel
            if old and panel and old.message_id != panel.message_id:
                await self._remove_button(old)

    async def _queue(self, update, context, key, session, question):
        busy = session.task is not None and not session.task.done()
        if busy and session.pending is not None:
            await self._reply(update, "Один вопрос уже в очереди. Подожди ответа или заверши чат.")
            return
        if not busy and sum(not task.done() for task in self.tasks) >= self.settings.ai_max_parallel:
            await self._reply(update, "🤖 AI занят. Повтори вопрос через несколько секунд.")
            if session.picker and update.callback_query:
                await self._show_picker(update, session.picker)
            return
        # Limits span this user's private/group/topic sessions, including restarts of a chat.
        now = monotonic()
        while self.request_times and next(iter(self.request_times.values()))[-1] <= now - 60:
            self.request_times.popitem(last=False)
        user_id = update.effective_user.id
        if user_id not in self.request_times and len(self.request_times) >= SESSION_CAPACITY * 2:
            await self._reply(update, "🤖 AI занят. Повтори вопрос через минуту.")
            return
        recent = self.request_times.setdefault(user_id, deque())
        while recent and recent[0] <= now - 60:
            recent.popleft()
        if len(recent) >= self.settings.ai_requests_per_minute:
            await self._reply(update, "🤖 Минутный лимит вопросов исчерпан. Попробуй чуть позже.")
            return
        recent.append(now)
        self.request_times.move_to_end(user_id)
        session.picker = None
        if busy:
            session.pending = (update, context, question)
            await self._reply(update, "Принял следующий вопрос. Отвечу после текущего.")
            return

        async def run():
            item = (update, context, question)
            while item and self.sessions.get(key) is session and self.allows(item[0]):
                await self._respond(item[0], item[1], key, session, item[2])
                item, session.pending = session.pending, None

        session.task = asyncio.create_task(run())
        self.tasks.add(session.task)
        session.task.add_done_callback(self.tasks.discard)

    async def _respond(self, update, context, key, session, question):
        voice_turn = question is None
        picker = None
        phase = "speech" if voice_turn else "backend"
        started = data_started = monotonic()
        backend_done = None
        progress_started = False
        session.waiting = None

        async def progress():
            nonlocal progress_started
            await asyncio.sleep(1.5)
            if self.sessions.get(key) is session:
                progress_started = True
                await self._reply(update, {"backend":"Получаю статистику…","speech":"Распознаю голосовое…"}.get(phase,"Анализирую…"),
                                  transient=True)

        notice = asyncio.create_task(progress())
        degraded = False
        model_context = {}
        try:
            if voice_turn:
                question = await self.speech.transcribe(update.message.voice)
                if self.sessions.get(key) is not session or not self.allows(update):
                    return
                spoken = " ".join(question.casefold().rstrip(".!?…").split())
                if spoken in STOP_WORDS or spoken == "/ai off":
                    self._stop(key)
                    await self._reply(update,"AI-чат завершён.")
                    return
                if question.startswith("/"):
                    raise SpeechError("Команды отправляй текстом.")
            async with asyncio.timeout(self.settings.ai_timeout_seconds + 20):
                if update.callback_query:
                    await self._panel(update, active=True)
                round_choice = None
                from app.reasoning import needs_round_interpretation, round_task
                from app.game_terms import normalize
                normalized = normalize(question)
                if needs_round_interpretation(normalized, session.analytics) and not round_task(normalized, session.analytics):
                    phase = "model"
                    try:
                        choice = await self.inference.complete(question, [], {
                            "format":"Продолжение беседы о текущей ЛВК. Выбери только код задачи: ceiling (можем догнать по звёздам), unused (оставшиеся атаки), performance (причины счёта), overview (положение клана), scout (следующий соперник)."
                        })
                    except InferenceUnavailable:
                        choice = "overview"
                    round_choice = choice.strip().lower()
                    if round_choice not in {"ceiling","unused","performance","overview","scout"}:
                        round_choice = "overview"
                phase = "backend"
                data_started = monotonic()
                async with asyncio.timeout(18):
                    result = await gather_ai_context(
                        question, user_id=update.effective_user.id,
                        group_id=self.settings.clan_group_id or 0,
                        private=update.effective_chat.type == "private", backend=self.backend,
                        bindings_store=self.bindings_store, previous=session.analytics,
                        round_choice=round_choice,
                        plan_loader=(lambda **kw: self.plan_loader(context, **kw)) if self.plan_loader else None,
                    )
                backend_done = monotonic()
                if result.sensitive:
                    session.analytics = {}
                    session.history.clear()
                else:
                    session.analytics = result.state
                answer = result.reply
                if result.choices:
                    picker = Picker(answer or "Выбери игрока.", tuple(result.choices)[:50])
                elif not answer and result.data:
                    answer = render(result.data)
                    phase = "model"
                    options = interpretations(result.data)
                    if len(options) > 1:
                        try:
                            choice = await self.inference.complete(
                                question, [], {"observations": answer, **options,
                                "format": "Сопоставь наблюдения с вопросом. Верни до трёх ключей подходящих выводов в порядке важности через пробел."})
                            keys = list(dict.fromkeys(choice.split()))
                            if 1 <= len(keys) <= 3 and all(k in options for k in keys):
                                summary = "\n".join(options[k] for k in keys)
                                if result.data.get("source") == "selection" and "почему" in question.casefold() and "подроб" not in question.casefold():
                                    answer = summary
                                else:
                                    answer = summary + "\n\n" + answer
                        except InferenceUnavailable as exc:
                            degraded = bool(exc.args and exc.args[0] in {"offline", "timeout", "model", "auth", "server"})
                elif not answer:
                    phase = "model"
                    model_context = dict(result.model_context)
                    use_tools = not model_context
                    if use_tools:
                        from app.knowledge import reference
                        model_context.update(await asyncio.to_thread(reference, question))
                    if session.brief:
                        model_context["style"] = "Ответь в одном-двух предложениях."
                    answer = await self.inference.complete(question, session.history, model_context, backend=self.backend if use_tools else None)
                    answer = re.sub(r"\*\*(.+?)\*\*", r"\1", answer, flags=re.S)
                    session.history.append((question, answer))
        except SpeechError as exc:
            answer = str(exc)
        except InferenceUnavailable as exc:
            reason = exc.args[0] if exc.args else "invalid"
            messages = {"offline": "Нет соединения с ноутбуком.", "auth": "Сервер отклонил API-ключ.",
                        "model": "Проверь выбранную модель и адрес API.", "context": "Превышен размер контекста.",
                        "server":"Ошибка сервера модели.", "request":"Сервер отклонил запрос.",
                        "timeout":"Истекло время генерации.", "invalid":"Некорректный ответ модели."}
            degraded = reason in {"offline", "timeout", "model", "auth", "server"}
            answer = "AI недоступен. " + messages.get(reason, messages["invalid"])
            if reference := model_context.get("gameReference"):
                answer += "\n\nПроверенная справка:\n" + reference
            logger.warning("AI request failed: %s", reason)
        except (httpx.HTTPError, TimeoutError, RuntimeError):
            answer = "Статистика CoC временно недоступна." if phase == "backend" else "Истекло время генерации."
            degraded = phase == "model"
            logger.warning("AI request failed during %s", phase)
        except Exception as exc:
            logger.warning("AI chat request failed (%s)", type(exc).__name__)
            answer = UNAVAILABLE
        finally:
            logger.info("AI response timings backend=%.2fs total=%.2fs phase=%s",
                        (backend_done or monotonic())-data_started, monotonic()-started, phase)
            # Once the progress send started, let it settle rather than losing its
            # message ID when the model finishes during Telegram delivery.
            if not progress_started:
                notice.cancel()
            with suppress(asyncio.CancelledError, TelegramError):
                await notice
            if session.waiting and self.sessions.get(key) is not session:
                with suppress(TelegramError):
                    await session.waiting.delete()
                session.waiting = None

        # A stop action removes the exact session and cancels its request.
        if self.sessions.get(key) is not session or not self.allows(update):
            return
        delivered = False
        text_message = None
        try:
            if degraded:
                answer += " Можно продолжать: справочник и статистика доступны, следующий вопрос снова попробует подключиться."
            if picker:
                session.picker = picker
                await self._show_picker(update, picker)
            else:
                text_message = await self._reply(update, answer)
            delivered = True
        except TelegramError as exc:
            logger.warning("Could not deliver AI reply (%s)", type(exc).__name__)
        finally:
            waiting, session.waiting = session.waiting, None
            if waiting:
                if delivered or self.sessions.get(key) is not session:
                    with suppress(TelegramError):
                        await waiting.delete()
                elif session.control and session.control.message_id == waiting.message_id:
                    # Keep the only usable exit button when final delivery fails.
                    with suppress(TelegramError):
                        await waiting.edit_text(
                            "Не удалось доставить ответ. Повтори вопрос или заверши чат.",
                            reply_markup=waiting.reply_markup,
                        )
                else:
                    with suppress(TelegramError):
                        await waiting.delete()


        if (voice_turn and text_message and phase != "speech" and not degraded and self.settings.ai_tts_enabled
                and self.allows(update) and self.sessions.get(key) is session and session.control is text_message):
            try:
                audio = await self.speech.speak(answer)
                if self.allows(update) and self.sessions.get(key) is session and session.control is text_message:
                    await self._reply(update, "", audio=audio)
            except (SpeechError, TelegramError):
                logger.info("Voice synthesis unavailable; text already delivered")
