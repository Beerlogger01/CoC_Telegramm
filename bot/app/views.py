"""Compact, HTML-only screens with explicit parents and full pagination."""

from __future__ import annotations

import html
import random
from telegram import InlineKeyboardButton as B, InlineKeyboardMarkup as K
from app.navigation import bounded_lines, page_index
from app.ui import cwl_player_progress, format_cwl_message, game_time

from app.phrases import WELCOME


def welcome_text(mention, name, tag, previous=None):
    choices = [x for x in WELCOME if x != previous]
    phrase = random.choice(choices)
    return (
        phrase.format(name=mention)
        + f"\n🎮 {html.escape(name)} · <code>{html.escape(tag)}</code>\n"
        "Штаб: /menu · Готовность к следующей войне: /ready"
    ), phrase


def home_keyboard(captain=False, *, ai=False):
    rows = [
        [
            B("⚔️ Войны", callback_data="menu_wars"),
            B("📋 Состав и готовность", callback_data="menu_ops"),
        ],
        [
            B("📊 Рейтинги", callback_data="menu_ratings"),
            B("👥 Игроки", callback_data="menu_topplayers"),
        ],
        [
            B("👤 Мои аккаунты", callback_data="menu_profile"),
            B("🏰 Жизнь клана", callback_data="menu_community"),
        ],
    ]
    if captain:
        rows.append([B("🛡️ Руководство · кики, повышения, бонусы", callback_data="menu_staff")])
    help_row = [B("❓ Помощь", callback_data="menu_help")]
    if ai:
        help_row.insert(0, B("🤖 AI", callback_data="menu_ai"))
    rows.append(help_row)
    return K(rows)


def hub_screen(kind):
    hubs = {
        "wars": (
            "⚔️ Войны клана",
            "Текущая война, семь раундов ЛВК и разбор завершённых боёв.",
            [
                [
                    ("⚔️ Текущая война", "menu_war"),
                    ("🏆 ЛВК · таблица и раунды", "menu_cwl"),
                ],
                [
                    ("📋 Рекомендации состава", "menu_nextwar"),
                    ("📜 История и разбор", "menu_warlog"),
                ],
            ],
        ),
        "ratings": (
            "📊 Рейтинги клана",
            "Выбери режим. Внутри рейтинга можно открыть вклад каждого показателя.",
            [
                [
                    ("⚔️ Рейтинг КВ", "menu_ratingwar"),
                    ("🏰 Сила аккаунтов", "village:list:0"),
                    ("🏆 Рейтинг ЛВК", "menu_ratingcwl"),
                ],
                [("🎁 Донат сезона", "menu_donate"), ("🏅 Зал славы", "menu_hall")],
            ],
        ),
        "community": (
            "🏰 Жизнь клана",
            "Данные клана, рейды и голосования.",
            [
                [("🏰 О клане", "menu_clan"), ("🏛️ Рейды", "menu_raids")],
                [("🗳 Голосования", "menu_polls"), ("⛏ Ресурсы", "menu_economy")],
            ],
        ),
    }
    title, description, rows = hubs[kind]
    return f"<b>{title}</b>\n\n{description}", K(
        [[B(label, callback_data=action) for label, action in row] for row in rows]
        + [[B("◀ Штаб", callback_data="menu_home")]]
    )


def cwl_screen(data, round_number=0, *, view="table", page=0):
    pager = []
    if view == "players":
        players = sorted((data.get("playerProgress") or {}).items(),
                         key=lambda item: (-(item[1].get("stars") or 0), -(item[1].get("playedRounds") or 0), item[0]))
        lines = ["🏆 <b>Игроки текущей ЛВК</b>",
                 "8 звёзд дают полную основную награду. Дополнительные медали распределяет руководство."]
        if data.get("partial"):
            lines.append("Сведения по текущему сезону неполные.")
        if not players:
            lines.append("Данные об участниках появятся после подтверждения сезона.")
        text, pager = _cwl_page(lines, players, page, "players", lambda item:
                              f"<b>{html.escape(str(item[1].get('name') or item[0])[:35])}</b> · "
                              + cwl_player_progress(item[1], data.get("partial", False)))
    elif view == "history":
        history = data.get("pastSeasons") or []
        lines = ["🏆 <b>История ЛВК</b>"]
        if not history:
            lines.append("Пока нет сохранённых результатов прошлых сезонов.")
        def historical_row(row):
            name = row.get("season") or "Сезон не подтверждён"
            return f"<b>{html.escape(str(name)[:50])}</b> · раундов {row['rounds']} · ⭐ {'≥' if row.get('partial') else ''}{row['stars']}"
        text, pager = _cwl_page(lines, history, page, "history", historical_row)
    elif not round_number or data.get("state") in {"notInWar", "unavailable"}:
        # Summary contains the standings; round detail is available below.
        text = format_cwl_message({**data, "rounds": []})
    else:
        war = next(
            (
                w
                for i, w in enumerate(data.get("rounds") or [], 1)
                if w.get("roundNumber", i) == round_number
            ),
            None,
        )
        text = f"🏆 <b>ЛВК · раунд {round_number} / 7</b>\n\n"
        if war:
            result = {
                "win": "✅ Победа",
                "loss": "❌ Поражение",
                "draw": "🤝 Ничья",
                "pending": "⏳ Не завершён",
                "unknown": "Результат уточняется",
            }
            text += (
                f"Соперник: <b>{html.escape(str(war.get('enemy') or '?'))}</b>\n"
                f"⭐ {war.get('stars') if war.get('stars') is not None else '—'} : {war.get('enemyStars') if war.get('enemyStars') is not None else '—'}\n"
                f"{result.get(war.get('result'), 'Результат уточняется')}\nНачало: {game_time(war.get('startTime'))}"
            )
        else:
            text += "Этот раунд ещё не опубликован или данные пока недоступны. Обнови таблицу позже."
    rows = [
        [
            B(
                str(n) + (" ✓" if n == round_number else ""),
                callback_data=f"cwl:round:{n}",
            )
            for n in range(1, 5)
        ],
        [
            B(
                str(n) + (" ✓" if n == round_number else ""),
                callback_data=f"cwl:round:{n}",
            )
            for n in range(5, 8)
        ],
        [
            B("📊 Таблица", callback_data="cwl:table:0"),
            B("🔄 Обновить", callback_data="menu_cwl"),
        ],
        [B("🏆 Планировщик ЛВК", callback_data="cwplan:schedule:0:0")],
        [
            B("⭐ Игроки сезона", callback_data="cwl:players:0"),
            B("🗂 Прошлые сезоны", callback_data="cwl:history:0"),
        ],
        [
            B("◀ Войны", callback_data="menu_wars"),
            B("🏠 Штаб", callback_data="menu_home"),
        ],
    ]
    if data.get("state") in {"notInWar", "unavailable"}:
        rows = rows[2:]
    if pager:
        rows.insert(0, pager)
    return text, K(rows)


def _cwl_page(lines, items, page, view, render_row):
    size = 8
    last_page = max(0, (len(items) - 1) // size)
    page = min(max(0, page), last_page)
    lines += [render_row(item) for item in items[page * size:(page + 1) * size]]
    buttons = []
    if page:
        buttons.append(B("◀", callback_data=f"cwl:{view}:{page - 1}"))
    if page < last_page:
        buttons.append(B("▶", callback_data=f"cwl:{view}:{page + 1}"))
    return "\n".join(lines), buttons


def warlog_screen(wars, page=0):
    page = page_index(page, len(wars), 6)
    lines = [
        "📜 <b>История войн</b>",
        "Только завершённые войны, которые бот успел сохранить.",
        "",
    ]
    rows = []
    for index in range(page * 6, min(len(wars), (page + 1) * 6)):
        war = wars[index]
        enemy = str((war.get("opponent") or {}).get("name") or "Соперник")
        title = f"{index + 1}. {enemy[:35]} · {game_time(war.get('startTime'))}"
        lines.append(html.escape(title))
        rows.append([B(title[:60], callback_data=f"warlog:view:{index}:0")])
    if not wars:
        lines.append(
            "История ещё не накоплена. Первый разбор появится после сохранения завершённой войны."
        )
    nav = []
    if page:
        nav.append(B("◀", callback_data=f"warlog:list:{page - 1}"))
    if (page + 1) * 6 < len(wars):
        nav.append(B("▶", callback_data=f"warlog:list:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([B("◀ Войны", callback_data="menu_wars")])
    return bounded_lines(lines), K(rows)


def war_review(war, index=0, page=0):
    clan, opponent = war.get("clan") or {}, war.get("opponent") or {}
    members = clan.get("members") or []
    page = page_index(page, len(members), 8)
    allowed = int(war.get("attacksPerMember") or 1)
    enemies = {
        m.get("tag"): m.get("townhallLevel", m.get("townHallLevel"))
        for m in opponent.get("members") or []
    }
    used = sum(min(len(m.get("attacks") or []), allowed) for m in members)
    lines = [
        f"📋 <b>Разбор {'ЛВК' if allowed == 1 else 'КВ'} · {html.escape(str(opponent.get('name') or 'Соперник'))}</b>",
        f"⭐ {clan.get('stars', '?')} : {opponent.get('stars', '?')} · Атаки {used}/{len(members) * allowed}",
        f"{game_time(war.get('startTime'))} · Страница {page + 1}/{max(1, (len(members) + 7) // 8)}",
        "",
    ]
    for member in members[page * 8 : (page + 1) * 8]:
        attacks = member.get("attacks") or []
        own_th = int(member.get("townhallLevel", member.get("townHallLevel", 0)) or 0)
        targets = []
        for attack in attacks[:allowed]:
            th = enemies.get(attack.get("defenderTag"))
            relation = (
                ("равная/выше" if th >= own_th else "ниже")
                if th and own_th
                else "TH неизвестна"
            )
            targets.append(f"{attack.get('stars', 0)}⭐ → TH{th or '?'} ({relation})")
        lines += [
            f"<b>{html.escape(str(member.get('name') or '?')[:40])}</b> · {len(attacks)}/{allowed}",
            "; ".join(targets) if targets else "⚠️ Назначен, атаки не использованы",
        ]
    if not members:
        lines.append("Подробности атак этой войны недоступны.")
    nav = []
    if page:
        nav.append(B("◀", callback_data=f"warlog:view:{index}:{page - 1}"))
    if (page + 1) * 8 < len(members):
        nav.append(B("▶", callback_data=f"warlog:view:{index}:{page + 1}"))
    rows = [nav] if nav else []
    rows.append([B("◀ К истории", callback_data=f"warlog:list:{index // 6}")])
    return bounded_lines(lines), K(rows)
