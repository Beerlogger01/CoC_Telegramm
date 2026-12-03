"""Classic Telegram views and season-scoped, authorized CWL decisions."""

from __future__ import annotations

import asyncio
import html
import sqlite3
from contextlib import closing

import httpx
from telegram import InlineKeyboardButton as B, InlineKeyboardMarkup as K

from app.backend_client import build_url, fetch_json
from app.navigation import acknowledge, back_buttons, bounded_lines, callback_data, page_index
from app.operations import STATUS
from app.settings import settings
from app.ui import game_time

LABELS = {
    "schedule": "⚔️ Следующий соперник",
    "enemy": "🛡️ Состав соперника",
    "team": "👥 Рекомендуемый состав",
    "rotation": "🔄 Ротация",
    "scout": "🔎 Разведка группы",
    "targets": "🎯 Цели и доборы",
    "rewards": "🎖 Звёзды и награды сезона",
    "fullrewards": "🎖 Прогноз наград",
}
SOURCES = {
    "confirmed": "Состав раунда опубликован API.",
    "registered": "Сценарий с сильнейшими из заявки соперника.",
    "public_clan": "Заявка скрыта. Сценарий по доступным игрокам клана.",
    "observed_roster": "Заявка скрыта. Сценарий по опубликованным составам других раундов.",
    "unavailable": "Заявка и публичный состав недоступны. Использован осторожный сценарий.",
}
RISKS = {
    "high": "высокий", "moderate": "средний", "low": "низкий", "incomplete": "мало данных",
}
REASONS = {
    "strength": "боевой состав", "rotation": "ротация к 8 ⭐", "required": "решение руководства",
    "preferred": "предпочтение руководства", "in_war": "участвует в бою",
}
STATES = {
    "preparation": "подготовка", "inWar": "в бою", "warEnded": "завершён",
    "forecast": "сценарий · порядок не опубликован", "unavailable": "данные отсутствуют",
}
READINESS = {"ready", "out", "heroes", "auto"}
DIRECTIVES = {"required", "preferred", "out", "auto"}



class DecisionStore:
    def __init__(self, path):
        self.path = path
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS cwl_planner_decisions (
                clan_tag TEXT NOT NULL, season TEXT NOT NULL, round INTEGER NOT NULL CHECK(round BETWEEN 1 AND 7),
                tag TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('instructions','readiness')),
                decision TEXT NOT NULL, actor INTEGER NOT NULL,
                PRIMARY KEY(clan_tag,season,round,tag,kind))""")

    def load(self, clan_tag, season):
        values = {"instructions": {}, "readiness": {}}
        with closing(sqlite3.connect(self.path, timeout=1)) as db:
            rows = db.execute("""SELECT round,tag,kind,decision,actor FROM cwl_planner_decisions
                               WHERE clan_tag=? AND season=? ORDER BY round,tag""", (clan_tag, season))
            for number, tag, kind, value, actor in rows:
                values[kind].setdefault(number, {})[tag] = (value, actor)
        return values

    def latest(self, clan_tag):
        with closing(sqlite3.connect(self.path, timeout=1)) as db:
            row = db.execute("""SELECT season FROM cwl_planner_decisions
                                WHERE clan_tag=? ORDER BY rowid DESC LIMIT 1""", (clan_tag,)).fetchone()
        return row[0] if row else None

    def put(self, clan, season, number, tag, kind, value, actor):
        with closing(sqlite3.connect(self.path, timeout=1)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            key = clan, season, number, tag, kind
            if value == "auto":
                db.execute("""DELETE FROM cwl_planner_decisions
                            WHERE clan_tag=? AND season=? AND round=? AND tag=? AND kind=?""", key)
                return
            if kind == "instructions" and value == "required":
                count, = db.execute("""SELECT COUNT(*) FROM cwl_planner_decisions
                                     WHERE clan_tag=? AND season=? AND round=? AND tag<>?
                                     AND kind=? AND decision='required'""", key).fetchone()
                if count >= 15:
                    raise ValueError("В этом раунде уже закреплено 15 игроков.")
            db.execute("""INSERT INTO cwl_planner_decisions VALUES(?,?,?,?,?,?,?)
                          ON CONFLICT(clan_tag,season,round,tag,kind) DO UPDATE
                          SET decision=excluded.decision,actor=excluded.actor""", (*key, value, actor))


def _name(value):
    return html.escape(str(value or "?")[:35])


def _keyboard(view, number, count, page, pages, leader, mutable=False):
    first = [[B(LABELS[k], callback_data=f"cwplan:{k}:{number}:0")]
             for k in LABELS if k != view]
    arrows = []
    if page:
        arrows.append(B("◀", callback_data=f"cwplan:{view}:{number}:{page - 1}"))
    if page + 1 < pages:
        arrows.append(B("▶", callback_data=f"cwplan:{view}:{number}:{page + 1}"))
    if arrows:
        first.append(arrows)
    if leader and mutable and view in {"team", "rotation"}:
        first.append([B("✏️ Изменить состав", callback_data=f"cwedit:list:{number}:0:-")])
    if count:
        first.append([B(f"{n}" + (" ✓" if n == number else ""), callback_data=f"cwplan:{view}:{n}:0")
                      for n in range(1, count + 1)])
    return K([*first, [B("🔄 Обновить", callback_data=f"cwplan:{view}:{number}:{page}"),
                      B("◀ ЛВК", callback_data="menu_cwl")]])


def planner_screen(data, view="schedule", number=0, page=0, *, leader=False):
    if data.get("status") != "ok":
        message = ("Планирование составов доступно для формата 15×15."
                   if data.get("status") == "unsupported_size" else
                   "Группа текущей ЛВК пока недоступна.")
        return f"🏆 <b>Планировщик ЛВК</b>\n\n{message}", back_buttons("menu_cwl")
    count = data["roundCount"]
    live = next((r["number"] for r in data["rounds"] if r.get("state") == "inWar"), None)
    number = number if 1 <= number <= count else (live if view == "targets" else None) or data.get("nextRound") or count
    row = data["rounds"][number - 1]
    lines = [f"<b>{LABELS[view]}</b>", ""]
    if view == "schedule":
        lines.append(f"ЛВК · {count} раундов · 15×15 · {data['totalSlots']} мест за сезон")
        if data.get("teamSize") is None:
            lines.append("Формат 15×15 пока принят для прогноза.")
        if data.get("nextRound"):
            rival = data["rounds"][data["nextRound"] - 1]
            lines.append(f"Ближайший редактируемый раунд: {rival['number']} · {_name(rival['enemyName'])}")
            if not rival["confirmedSchedule"]:
                lines.append("Соперник выбран для осторожного сценария.")
            elif rival.get("startTime"):
                lines.append(f"Начало боя: {game_time(rival['startTime'])}")
        if data.get("currentPlace") is not None:
            text = f"Место по доступным результатам: {data['currentPlace']}"
            if data.get("projectedPlace") is not None:
                text += f" · сценарий: {data['projectedPlace']}"
            lines.append(text)
        if data.get("pointsToSecond") is not None:
            lines.append(f"Чтобы обойти текущую отметку второго места: {data['pointsToSecond']} очк. с учётом побед. Соперники ещё могут набрать очки.")
        if data.get("partial"):
            lines.append("Часть результатов группы пока недоступна.")
        validation = data.get("validation") or {}
        if validation.get("wars"):
            lines.append(f"Проверка по известным составам: {validation['wars']} войн, средняя ошибка {validation['starsMAE']} ⭐ на сторону.")
            if validation.get("baselineStarsMAE") is not None:
                lines.append(f"База сравнения (30 ⭐ на сторону): ошибка {validation['baselineStarsMAE']} ⭐. Это не вероятность победы.")
        lines.append("")
        for item in data["rounds"]:
            score = (" · " + ":".join(str(item[k]) if item.get(k) is not None else "—"
                                     for k in ("stars", "enemyStars"))) if item.get("state") in {"inWar", "warEnded"} else ""
            lines.append(f"{item['number']}. {_name(item.get('enemyName'))} · {STATES.get(item['state'], 'ожидание')}{score}")
    elif view == "scout":
        opponents = data.get("group") or []
        page = page_index(page, len(opponents), 1)
        if opponents:
            rival = opponents[page]
            lines += [_name(rival["name"]), SOURCES.get(rival["rosterSource"], "Состав неизвестен."),
                      "Топ по модели: " + ", ".join(_name(p["name"]) for p in rival.get("threats", []))]
            lines.append("TH предполагаемых 15: " + ", ".join(f"TH{th} × {n}" for th,n in rival.get("strongestAvailableTownHalls", {}).items()))
            for battle in rival.get("results", []):
                lines.append(f"Против {_name(battle['enemy'])}: {battle['stars'] if battle['stars'] is not None else '—'}–{battle['against'] if battle['against'] is not None else '—'} ⭐ · атак {battle['used'] if battle['used'] is not None else '—'} · замен {battle['changes'] if battle['changes'] is not None else '—'}")
        return bounded_lines(lines), _keyboard(view, number, count, page, max(1,len(opponents)), leader)
    elif view == "targets":
        lines.append(f"Раунд {number}. Прибавка к лучшему результату по базе:")
        for hit in row.get("targets", []):
            lines.append(f"{_name(hit['attacker'])} → {_name(hit['target'])} · было {hit['best']} ⭐ · оценка +{hit['gain']}")
        if not row.get("targets"):
            lines.append("Пока нет подтверждённых целей или доступных атак.")
    elif view in {"rewards", "fullrewards"}:
        rewards = data.get("rewards") or []
        page = page_index(page, len(rewards), 10)
        qualified = sum(p["stars"] >= 8 for p in rewards)
        count_label = f"Набрали 8 ⭐: {qualified}"
        if leader:
            count_label += f" · по сценарию: {sum(bool(p['projectedFullReward']) for p in rewards)}"
        lines += [count_label, "8 ⭐ дают полную награду за место клана. Дополнительные бонусы распределяет руководство.", ""]
        for p in rewards[page * 10:(page + 1) * 10]:
            stars = f"≥{p['stars']}" if p.get("partial") else str(p["stars"])
            remaining = p.get("starsToEight")
            line = f"{_name(p['name'])} · Звёзды текущей ЛВК: {stars}/8 · до 8: {remaining if remaining is not None else 'неизвестно'}"
            if leader and p["plannedRounds"]:
                line += " · раунды " + ", ".join(map(str, p["plannedRounds"]))
            lines.append(line)
        return bounded_lines(lines), _keyboard(view, number, count, page, max(1, (len(rewards) + 9) // 10), leader)
    else:
        lines += [f"Раунд {number}/{count} · {_name(row.get('enemyName'))}"]
        if not row.get("confirmedSchedule"):
            lines.append("Соперник в этом раунде пока не подтверждён.")
        if row.get("state") == "warEnded":
            score = ":".join(str(row[k]) if row.get(k) is not None else "—" for k in ("stars", "enemyStars"))
            lines.append(f"Раунд завершён · {score} ⭐")
        elif view == "enemy":
            lines.append(SOURCES.get(row.get("enemySource"), "Сведения о составе пока недоступны."))
            halls = " · ".join(f"TH{th} × {count}" for th, count in row.get("enemyTownHalls", {}).items())
            if row.get("enemyUnknown"):
                halls += f" · неизвестно: {row['enemyUnknown']}"
            if halls:
                lines.extend((halls.strip(" ·"), ""))
            enemy_lineup = row.get("enemyLineup") or []
            if enemy_lineup:
                coverage = sum(bool(p.get("developmentCoverage")) for p in enemy_lineup)
                lines.append(f"Данные о развитии: {coverage}/{len(enemy_lineup)} игроков")
            lines += [f"{i}. {_name(p['name'])} · TH{p.get('townHallLevel') or '?'}"
                      for i, p in enumerate(enemy_lineup, 1)]
        elif view == "team":
            team = row.get("lineup") or []
            lines.append(f"В составе {len(team)}/15 · риск: {RISKS.get(row.get('risk'), '—')}")
            if row.get("expectedStars") is not None:
                lines.append(f"Прогноз: {row['expectedStars']} : {row['expectedEnemyStars']} ⭐")
                lines.append("Оценка по TH, развитию, дисциплине и атакам по равным TH.")
            if data.get("projectedPlace") is not None:
                lines.append(f"Сценарий по итогам сезона: {data['projectedPlace']}-е место")
            if not data.get("registrationKnown"):
                lines.append("Полная заявка скрыта. Учтены только участники, которых подтвердил API.")
            if leader and row.get("blockedRequired"):
                lines.append("Недоступны закреплённые игроки: " + ", ".join(map(_name, row["blockedRequired"])))
            lines.append("")
            for i, p in enumerate(team, 1):
                rating = f" · {p['expectedStars']} ⭐" if p["expectedStars"] is not None else ""
                response = STATUS.get(p.get("readiness"), STATUS["unknown"])
                lines.append(f"{i}. {_name(p['name'])} · TH{p.get('townHallLevel') or '?'}{rating} · {REASONS[p['reason']]}" + (f" · {response}" if leader else ""))
        else:
            entries = [p for p in row.get("lineup") or [] if p["reason"] in {"rotation", "preferred", "required"}]
            lines += ["Ротация допустима при сохранении запаса по звёздам и прикрытии двух верхних целей."]
            if entries:
                stars = {p["tag"]: p.get("starsToEight") if p.get("starsToEight") is not None else "неизвестно" for p in data.get("rewards") or []}
                lines += [f"{_name(p['name'])} · {REASONS[p['reason']]} · до 8 ⭐: {stars.get(p['tag'], '—')}" for p in entries]
            elif row.get("mutable"):
                lines.append("На этот раунд выбран боевой состав.")
            reserve = row.get("reserve") or []
            if reserve:
                lines.append("Резерв по боевой оценке: " + ", ".join(_name(p["name"]) for p in reserve[:10]))
            if row.get("suggestedOut") or row.get("suggestedIn"):
                names = {p["tag"]: p["name"] for p in data.get("registration") or []}
                for key, label in (("suggestedOut", "Освободить места"), ("suggestedIn", "Добавить")):
                    if row[key]:
                        lines.append(f"{label}: " + ", ".join(_name(names.get(t, t)) for t in row[key]))
            if row.get("mutable"):
                lines.extend(("", f"Своя готовность: /cwlready {number} #ТЕГ ready",
                              f"Для руководства: /cwlfix {number} #ТЕГ required|preferred|out|auto"))
    if view == "schedule" and row.get("mutable"):
        lines += ["", f"Своя готовность: /cwlready {number} #ТЕГ ready|out|heroes|auto"]
    return bounded_lines(lines), _keyboard(view, number, count, 0, 1, leader, row.get("mutable", False))


class CwlPlanner:
    def __init__(self, path, send, captain, normalize_tag):
        self.store = DecisionStore(path)
        self.send = send
        self.captain = captain
        self.normalize_tag = normalize_tag

    @staticmethod
    def _owns(storage, group_id, actor, tag):
        return any(a.token_verified and a.coc_player_tag == tag for a in storage.get_user_accounts(group_id, actor))

    def _options(self, storage, clan_tag, group_id):
        season = self.store.latest(clan_tag)
        if not season:
            return {}
        options = {"season": season}
        for kind, by_round in self.store.load(clan_tag, season).items():
            options[kind] = {
                number: {tag: value for tag, (value, actor) in choices.items()
                         if kind == "instructions" or self._owns(storage, group_id, actor, tag)}
                for number, choices in by_round.items()
            }
        return options

    async def load(self, context, *, exclude=None):
        storage = context.application.bot_data["storage"]
        clan = settings.coc_clan_tag or ""
        options = await asyncio.to_thread(self._options, storage, clan, settings.clan_group_id or 0)
        if exclude:
            season, number, tag = exclude
            if options.get("season") != season:
                options = {"season": season}
            options.setdefault("instructions", {}).setdefault(number, {})[tag] = "out"
        async with httpx.AsyncClient(timeout=max(44, settings.request_timeout_seconds)) as client:
            if options:
                response = await client.post(build_url("/cwl/planner/evaluate"), json=options)
                if exclude or response.status_code != 409:
                    response.raise_for_status()
                    plan = response.json()
                    if not exclude:
                        from app.lineup_archive import observe
                        await asyncio.to_thread(observe, self.store.path, clan, plan)
                    return plan
            response = await client.get(build_url("/cwl/planner"))
            response.raise_for_status()
            plan = response.json()
            from app.lineup_archive import observe
            await asyncio.to_thread(observe, self.store.path, clan, plan)
            return plan

    async def _can_view(self, update, context):
        chat, user = update.effective_chat, update.effective_user
        if chat is None or user is None:
            return False
        if chat.type in {"group", "supergroup"}:
            return settings.clan_group_id is not None and chat.id == settings.clan_group_id
        if chat.type != "private":
            return False
        storage = context.application.bot_data["storage"]
        return bool(await asyncio.to_thread(storage.get_user_accounts, settings.clan_group_id or 0, user.id))

    async def show(self, update, context, view="schedule", number=0, page=0):
        if not await self._can_view(update, context):
            await self.send(update, "Планировщик доступен в группе клана и в личке после привязки аккаунта.")
            return
        leader = await self._can_manage(update, context) if view in {"team", "rotation", "fullrewards"} else False
        try:
            data = await self.load(context)
            context.user_data["planner_screen_season"] = data.get("seasonId")
            text, keyboard = planner_screen(data, view, number, page, leader=leader)
            await self.send(update, text, reply_markup=keyboard)
        except (httpx.HTTPError, sqlite3.Error):
            await self.send(update, "Планировщик ЛВК временно недоступен. Попробуй /cwlplan.",
                            reply_markup=back_buttons("menu_cwl"))

    async def command(self, update, context):
        await self.show(update, context)

    async def callback(self, update, context):
        await acknowledge(update)
        _, view, raw_number, raw_page = callback_data(update).split(":")
        await self.show(update, context, view, int(raw_number), int(raw_page))

    async def edit_callback(self, update, context):
        """Edit explicit leadership decisions with fresh authorization on every tap."""
        await acknowledge(update)
        if not await self._can_manage(update, context):
            await self.send(update, "🛡️ Изменять состав может руководство CoC.",
                            reply_markup=back_buttons("menu_cwl"))
            return
        try:
            _, action, raw_number, raw_page, argument = callback_data(update).split(":")
            number, page = int(raw_number), int(raw_page)
            plan = await self.load(context)
            row = next((r for r in plan.get("rounds", []) if r["number"] == number), {})
            if context.user_data.get("planner_screen_season") != plan.get("seasonId"):
                raise ValueError("Сезон изменился. Открой /cwlplan заново.")
            if plan.get("status") != "ok" or not row.get("mutable"):
                raise ValueError("Этот раунд сейчас закрыт для изменений.")
            players = plan.get("registration") or []
            if action == "set":
                tag, value = argument.rsplit("_", 1)
                if value not in DIRECTIVES or tag not in {p["tag"] for p in players}:
                    raise ValueError("Игрок или решение больше недоступны. Обнови план.")
                await asyncio.to_thread(self.store.put, settings.coc_clan_tag or "", plan["seasonId"],
                                        number, tag, "instructions", value, update.effective_user.id)
                # Recalculate from the newly saved decisions before showing the result.
                await self.show(update, context, "team", number)
                return
            if action == "pick":
                player = next((p for p in players if p["tag"] == argument), None)
                if player is None:
                    raise ValueError("Игрок больше не входит в подтверждённую заявку.")
                labels = (("📌 Закрепить", "required"), ("👍 Предпочесть", "preferred"),
                          ("🚫 Исключить", "out"), ("↩️ Автоподбор", "auto"))
                keyboard = [[B(label, callback_data=f"cwedit:set:{number}:{page}:{argument}_{value}")]
                            for label, value in labels]
                keyboard.append([B("◀ К игрокам", callback_data=f"cwedit:list:{number}:{page}:-")])
                await self.send(update, f"<b>Раунд {number} · {_name(player.get('name'))}</b>\nВыбери решение руководства.",
                                reply_markup=K(keyboard))
                return
            if action != "list":
                raise ValueError("Действие недоступно.")
            page = page_index(page, len(players), 8)
            keyboard = [[B(str(p.get("name") or p["tag"])[:35],
                           callback_data=f"cwedit:pick:{number}:{page}:{p['tag']}")]
                        for p in players[page * 8:(page + 1) * 8]]
            arrows = []
            if page:
                arrows.append(B("◀", callback_data=f"cwedit:list:{number}:{page - 1}:-"))
            if (page + 1) * 8 < len(players):
                arrows.append(B("▶", callback_data=f"cwedit:list:{number}:{page + 1}:-"))
            if arrows:
                keyboard.append(arrows)
            keyboard.append([B("◀ К составу", callback_data=f"cwplan:team:{number}:0")])
            await self.send(update, f"<b>Изменить состав · раунд {number}</b>\nВыбери игрока из подтверждённой заявки.",
                            reply_markup=K(keyboard))
        except ValueError as exc:
            await self.send(update, html.escape(str(exc)), reply_markup=back_buttons("menu_cwl"))
        except (httpx.HTTPError, sqlite3.Error):
            await self.send(update, "Изменение не сохранено. Попробуй снова позже.",
                            reply_markup=back_buttons("menu_cwl"))

    async def _can_manage(self, update, context):
        if not await self._can_view(update, context):
            return False
        storage = context.application.bot_data["storage"]
        try:
            async with httpx.AsyncClient(timeout=settings.request_timeout_seconds) as client:
                return await self.captain(user_id=update.effective_user.id, group_id=settings.clan_group_id or 0,
                                          backend=lambda path: fetch_json(client, path), bindings_store=storage)
        except httpx.HTTPError:
            return False

    async def fix(self, update, context):
        if not await self._can_manage(update, context):
            await self.send(update, "🛡️ Нужен подтверждённый аккаунт главы или соруководителя CoC. Подтверди его через /bind.")
            return
        await self._change(update, context, "instructions", DIRECTIVES,
                           "Формат /cwlfix 2 #ТЕГ required|preferred|out|auto")

    async def ready(self, update, context):
        if not await self._can_view(update, context):
            await self.send(update, "Открой план в группе клана или в личке после привязки.")
            return
        await self._change(update, context, "readiness", READINESS,
                           "Формат /cwlready 2 #ТЕГ ready|out|heroes|auto")

    async def _change(self, update, context, kind, choices, usage):
        try:
            raw_number, raw_tag, value = context.args
            number, tag = int(raw_number), self.normalize_tag(raw_tag)
            if not tag or tag.count("#") != 1 or len(tag) > 15 or number not in range(1, 8) or value not in choices:
                raise ValueError(usage)
        except (ValueError, TypeError):
            await self.send(update, usage)
            return
        actor = update.effective_user.id
        storage = context.application.bot_data["storage"]
        if kind == "readiness" and not await asyncio.to_thread(
            self._owns, storage, settings.clan_group_id or 0, actor, tag
        ):
            await self.send(update, "Для ответа привяжи свой игровой аккаунт через /bind.")
            return
        try:
            plan = await self.load(context)
            row = next((r for r in plan.get("rounds", []) if r["number"] == number), {})
            if plan.get("status") != "ok" or not row.get("mutable"):
                raise ValueError("Этот раунд сейчас закрыт для изменений.")
            if tag not in {p["tag"] for p in plan.get("registration", [])}:
                raise ValueError("API пока не подтверждает, что аккаунт входит в текущую заявку ЛВК.")
            await asyncio.to_thread(self.store.put, settings.coc_clan_tag or "", plan["seasonId"],
                                    number, tag, kind, value, actor)
            descriptions = {**STATUS, "auto": "Автоматический подбор", "required": "Закреплён",
                            "preferred": "Предпочтение", "out": "Исключён"} if kind == "instructions" else {**STATUS, "auto": "Ответ сброшен"}
            view = "team" if kind == "instructions" else "schedule"
            button = K([[B("Открыть планировщик", callback_data=f"cwplan:{view}:{number}:0")]])
            await self.send(update, f"Раунд {number} · {tag} · {descriptions[value]}", reply_markup=button)
        except ValueError as exc:
            await self.send(update, html.escape(str(exc)))
        except (httpx.HTTPError, sqlite3.Error):
            await self.send(update, "Изменение не сохранено. Попробуй снова позже.")

async def load_effective_plan(context, **kwargs):
    """For authenticated analytics callers that already enforce the required role."""
    return await context.application.bot_data["cwl_planner"].load(context, **kwargs)
