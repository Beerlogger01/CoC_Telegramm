"""Read-only, deterministic Telegram-to-backend analytics. No model-selected URLs or SQL."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import re
from urllib.parse import quote

import httpx

from app.access_policy import highest_role
from app.settings import settings


@dataclass
class AnalyticsResult:
    data: dict = field(default_factory=dict)
    state: dict = field(default_factory=dict)
    reply: str | None = None
    choices: tuple = ()
    sensitive: bool = False
    model_context: dict = field(default_factory=dict)


def fields(row, *keys):
    return {key: row[key] for key in keys if key in row}


def player_facts(player):
    result = fields(
        player,
        "tag",
        "name",
        "townHallLevel",
        "league",
        "expLevel",
        "warStars",
        "donations",
        "raidLoot",
        "warPreference",
        "history",
        "cwlHistory",
        "cwlCurrent",
        "clanRank",
        "selectionScore",
        "scoreWeights",
        "scoreComponents",
        "confidence",
        "relativeStrength",
        "townHallPeers",
        "strengthCoverage",
    )
    for key in ("history", "cwlHistory", "cwlCurrent"):
        if isinstance(record := result.get(key), dict):
            result[key] = fields(
                record,
                "wars",
                "attacksUsed",
                "attacksPossible",
                "missedAttacks",
                "stars",
                "qualityPct",
                "reliabilityPct",
                "knownTargetAttacks",
                "playedRounds",
                "starsToEight",
                "seasonId",
                "partial",
                "completedStars",
                "averageStars", "lowerTH", "equalTH", "higherTH",
            )
    return result


def topic(text):
    if re.search(r"состав(?:ляется|лен|ляющ)|из чего состоит", text) and "рейтинг" in text:
        return "rating"
    if re.search(r"(?:как ид[её]т|текущ|сейчас|сч[её]т|соперник).*?(?:войн|\bкв\b)|(?:войн|\bкв\b).*?(?:сч[её]т|соперник|время)", text) and "лвк" not in text:
        return "current_war"
    if "трипл" in text:
        return "triples"
    intents = (
        ("promotion", ("повыс", "повыш", "соруковод", "продвин", "promot")),
        ("demotion", ("пониз", "пониж", "demot")),
        ("kick", ("кик", "выгн", "исключ", "kick")),
        ("plan", ("ротац", "постав", "состав", "lineup")),
        ("bonus", ("бонус", "медал")),
        (
            "growth",
            (
                "кто больше всего вырос",
                "кто вырос",
                "кто сильнее вырос",
                "прогресс клана",
            ),
        ),
        ("defense", ("защитник", "лучшая защита", "лучше защита", "сильнее защита")),
        ("equal", ("против равн", "по равн")),
        (
            "battles",
            ("история атак", "историю атак", "последние атаки", "последних атак"),
        ),
        ("wars", ("проигра", "поражени", "последние войны", "история войн")),
        (
            "season",
            ("сезон лвк", "звёзд сезона", "звезд сезона", "звёзд лвк", "звезд лвк"),
        ),
        (
            "rating",
            ("рейтинг", "выше", "качеств", "сравни", "дисциплин"),
        ),
        (
            "profile",
            (
                "статистик", "кто такой", "кто такая", "ты знаешь", "про меня", "войн", "кубк", "боев", "боёв", "звезд", "звёзд", "клан", "по игроку",
                "аккаунт",
                "игрок",
                "профиль",
                "защит",
                "рейд",
                "прогресс",
                "развит",
                "развив",
                "донат",
                "активност",
                "активен",
                "легенд",
                "лиги",
                "расскажи про",
            ),
        ),
    )
    for name, stems in intents:
        if any(stem in text for stem in stems):
            if name == "battles" and ("легенд" in text or "рейтинг" in text):
                return "profile"
            return name
    return None


async def verified_leader(**kwargs):
    allowed, _ = await leadership_check(**kwargs)
    return allowed


async def leadership_check(*, user_id, group_id, backend, bindings_store):
    """Check current CoC role on a token-proven account in the configured clan."""
    if not settings.coc_clan_tag:
        return False, "Клан для проверки не настроен."
    try:
        accounts = await asyncio.to_thread(
            bindings_store.get_user_accounts, group_id, user_id
        )
        verified = {a.coc_player_tag for a in accounts if a.token_verified}
        if not accounts:
            return False, "Нет привязки аккаунта. Используй /bind."
        if not verified:
            return False, "Нужен подтверждённый аккаунт CoC. Подтверди владение через /bind."
        roster = await backend("/clan?fresh=true")
        members = roster["memberList"]
        if (
            roster.get("tag") != "#" + settings.coc_clan_tag.strip().upper().lstrip("#")
            or not members
            or len({p["tag"] for p in members}) != len(members)
            or len(members) != roster.get("members")
        ):
            return False, "Не удалось подтвердить полный состав клана. Повтори проверку позже."
        role = highest_role(verified, members)
        return role in {"leader", "coLeader"}, "У подтверждённых аккаунтов нет роли главы или соруководителя."
    except (LookupError, TypeError, ValueError, RuntimeError, OSError, httpx.HTTPError):
        return False, "Сервис проверки роли временно недоступен. Повтори /staff позже."


async def gather_ai_context(
    question,
    *,
    user_id,
    group_id,
    private,
    backend,
    bindings_store,
    previous,
    plan_loader=None,
    round_choice=None,
):
    if not previous.get("pending"):
        # Split only independent questions with explicit clause boundaries. Reuse normal
        # routing and permissions per clause. Conversational follow-ups keep one context.
        clauses = [s.strip(" ?!.") for s in re.split(r"\?\s+|\s*[;\n]\s*|,?\s+(?:а|и)\s+ещ[её]\s+", question, flags=re.I) if s.strip(" ?!.")]
        if 2 <= len(clauses) <= 3 and all(topic(c.casefold()) in {"current_war","growth","wars","season"}
                                            or "руды" in c.casefold() or "рудой" in c.casefold() for c in clauses):
            from app.ai_facts import render
            lines = []
            state = {}
            sensitive = False
            for clause in clauses:
                part = await gather_ai_context(clause, user_id=user_id,group_id=group_id,private=private, backend=backend,
                    bindings_store=bindings_store,previous=previous,plan_loader=plan_loader)
                if part.choices:
                    return part
                lines.append(part.reply or (render(part.data) if part.data else "Для этой части вопроса нет подтверждённых данных."))
                sensitive |= part.sensitive
                state = part.state or state
            return AnalyticsResult(reply="\n\n".join(lines)[:1900],state={} if sensitive else state,sensitive=sensitive)
    selected = question.strip().upper()
    if previous.get("pending"):
        options = previous.get("options", [])
        if selected not in options:
            matches = [
                tag
                for label, tag in previous.get("names", [])
                if label.casefold() == question.strip().casefold()
            ]
            if len(matches) == 1 and matches[0] in options:
                selected = matches[0]
        if selected in options:
            question = previous["pending"] + " " + selected
    from app.game_terms import definition, normalize
    text = normalize(question)
    from app.game_knowledge import advice_context, army, card
    from app.reasoning import local_fact, round_task, explain_round
    if ("план развития" in text or "что улучшить" in text) and (previous.get("army") or any(w in text for w in ("мой","моей","моём","аккаунт"))):
        from app.economy import account_development
        return AnalyticsResult(reply=await account_development(text,previous,bindings_store,group_id,user_id,backend,private),state=previous)
    if "звёздный бонус" in text or "звездный бонус" in text:
        from app.economy import ore_answer
        return AnalyticsResult(reply=ore_answer(text))
    if "улучш" in text and re.search(r"\d+\s*(?:→|[-–]|до|на)\s*\d+", text):
        from app.economy import upgrade_answer
        return AnalyticsResult(reply=upgrade_answer(text))
    if re.search(r"\bруд[аыеуой]*\b",text) and any(x in text for x in ("сколько","цен","сто","уров","доход","запас")):
        from app.economy import ore_answer
        return AnalyticsResult(reply=ore_answer(text))
    if answer := local_fact(text):
        return AnalyticsResult(reply=answer)
    if any(q in text for q in ("что ты умеешь", "что ты вообще умеешь", "твои возможности")):
        from app.assistant_tools import DESCRIPTIONS
        return AnalyticsResult(reply=" ".join(DESCRIPTIONS.values()) + " Могу проверить ход ЛВК и доборы, сравнить игроков и предложить состав. /cwlplan — разведка и ротация, /guide — справочник, /army — состав для атаки. /staff проверяет полномочия руководства.")
    if any(q in text for q in ("кто я", "сколько у меня аккаунтов", "мои аккаунты")):
        accounts = await asyncio.to_thread(bindings_store.get_user_accounts, group_id, user_id)
        tags = [a.coc_player_tag for a in accounts if a.token_verified]
        return AnalyticsResult(reply=f"Подтверждённых аккаунтов: {len(tags)}." + (" " + ", ".join(tags) if private and tags else ""),
                               state={"tags":tags} if private else {})
    task = round_task(text, previous)
    if task is None and round_choice in {"ceiling", "unused", "performance", "overview", "scout"}:
        task = round_choice
    exclude_self = "убрать" in text and ("меня" in text or previous.get("excludeSelf"))
    if exclude_self and not private:
        return AnalyticsResult(reply="Для сценария со своими привязками открой личный AI-чат.")
    if exclude_self:
        task = "team"
    compare_actual = "состав" in text and "фактич" in text and ("рекоменд" in text or "прогноз" in text)
    if task == "team" or exclude_self or compare_actual:
        if private and not any(a.token_verified for a in await asyncio.to_thread(bindings_store.get_user_accounts, group_id, user_id)):
            return AnalyticsResult(reply="Подтверди аккаунт через /bind для доступа к планировщику.")
    if task in {"scout", "team"} or compare_actual:
        plan = await plan_loader() if plan_loader else await backend("/cwl/planner")
        if compare_actual:
            row = max((r for r in plan.get("rounds", []) if r["state"] == "warEnded"), key=lambda r:r["number"], default={})
            cmp = row.get("comparison")
            if not cmp:
                return AnalyticsResult(reply="Для последней завершённой ЛВК-войны нет пары из довоенной рекомендации и полного фактического состава.")
            return AnalyticsResult(reply=f"Раунд {row['number']}. Вышли вместо рекомендованных: {', '.join(cmp['added']) or 'никто'}. Не участвовали: {', '.join(cmp['absent']) or 'никто'}. Ожидание {cmp['expected']} ⭐, факт {row['stars']}. Эффект замены по одному бою не измерить.")
        row = next((r for r in plan.get("rounds", []) if r["number"] == plan.get("nextRound")), {})
        if not row:
            return AnalyticsResult(reply="Ближайший раунд ЛВК пока неизвестен.")
        lines = [f"Раунд {row['number']} · {row.get('enemyName') or 'соперник неизвестен'}" +
                 ("" if row.get("confirmedSchedule") else " (сценарий, порядок не подтверждён)")]
        lines.append("Состав опубликован." if row.get("enemySource") == "confirmed" else "Состав противника оценочный.")
        lines.append(", ".join(f"TH{th} × {n}" for th,n in row.get("enemyTownHalls", {}).items()))
        if exclude_self:
            accounts = await asyncio.to_thread(bindings_store.get_user_accounts, group_id, user_id)
            own = [a.coc_player_tag for a in accounts if a.token_verified]
            chosen = next((t for t in own if t.casefold() in text.split()), None)
            if chosen is None and len(own) == 1:
                chosen = own[0]
            if chosen is None:
                return AnalyticsResult(reply="Какой аккаунт исключить из сценария?" if own else "Нет подтверждённых аккаунтов.",
                    choices=tuple((t,t) for t in own), state={"pending":"убрать меня", "excludeSelf":True, "options":own})
            if chosen not in {p["tag"] for p in row.get("lineup", [])}:
                return AnalyticsResult(reply="Этого аккаунта уже нет в рекомендуемом составе.")
            if not plan_loader or not row.get("mutable"):
                return AnalyticsResult(reply="Сценарий доступен только для открытого раунда.")
            other = await plan_loader(exclude=(plan["seasonId"], row["number"], chosen))
            changed = next((r for r in other.get("rounds", []) if r["number"] == row["number"]), {})
            if changed.get("enemyTag") != row.get("enemyTag") or not changed.get("mutable"):
                return AnalyticsResult(reply="Состояние раунда изменилось. Обнови прогноз.")
            additions = [p["name"] for p in changed.get("lineup", []) if p["tag"] not in {m["tag"] for m in row["lineup"]}]
            return AnalyticsResult(reply=f"Сценарий без {chosen}. Замена: {', '.join(additions) or 'нет'}. Ожидание наших звёзд: {row.get('expectedStars')} → {changed.get('expectedStars')}. Решение руководства сохранено.", state={"subject":"cwl"})
        if task == "team":
            lines.append(", ".join(p["name"] for p in row.get("lineup", [])))
            if row.get("expectedStars") is not None:
                lines.append(f"Ожидание по модели: {row['expectedStars']} против {row.get('expectedEnemyStars')}.")
            lines.append("Подбор учитывает дисциплину, атаки по равным TH и оборону. Ротация ограничена запасом по звёздам.")
        return AnalyticsResult(reply="\n".join(filter(None, lines)), state={"subject":"cwl"})
    if task:
        return AnalyticsResult(reply=explain_round(await backend("/cwl?current_only=true"), task), state={"subject":"cwl"})
    if any(w in text for w in ("подъеби", "подколи", "прожарь")) and "атак" in text and ("мои" in text or "меня" in text):
        if not private:
            return AnalyticsResult(reply="Назови игровой тег для публичного разбора. Свои привязки можно обсудить в личке.")
        accounts = await asyncio.to_thread(bindings_store.get_user_accounts, group_id, user_id)
        actor = next((a.coc_player_tag for a in accounts if a.token_verified), None)
        if not actor:
            return AnalyticsResult(reply="Сначала подтверди игровой аккаунт через /bind.")
        attacks = await backend("/analytics/attacks/" + quote(actor, safe=""))
        scores = [h["stars"] for h in attacks.get("recentAttacks", [])[:4] if type(h.get("stars")) is int and 0 <= h["stars"] <= 3]
        if not scores:
            return AnalyticsResult(reply="Архив не содержит твоих недавних атак. Подкалывать пока не за что.")
        fact = f"{actor} · последние атаки в архиве: " + ", ".join(map(str,scores)) + " ⭐."
        return AnalyticsResult(model_context={"gameReference":fact, "format":"Одна короткая шутка о результате. Не добавляй цифр, имён, войск или событий."}, state={"tags":[actor]})
    if any(w in text for w in ("систематически пропуска", "регулярно пропуска", "постоянно пропуска")):
        mode = "cwl" if "лвк" in text else "war"
        data = await backend("/next-war?mode=" + mode)
        lines = []
        for p in data.get("clanRanking", []):
            record = p.get("cwlHistory" if mode == "cwl" else "history") or {}
            missed = record.get("missedAttacks") or 0
            if missed:
                lines.append((missed, f"{p.get('name')}: пропущено {missed} из {record.get('attacksPossible','?')} атак за {record.get('wars','?')} войн."))
        return AnalyticsResult(reply=("Архив " + ("ЛВК" if mode=="cwl" else "КВ") + ".\n" + "\n".join(v for _,v in sorted(lines,reverse=True)[:10])) if lines else "Подтверждённых пропусков в доступном архиве нет.")
    if "рейтинг" in text and "атак" in text and not previous.get("tags") and "почему" in text and re.search(r"\d",text):
        return AnalyticsResult(reply="Итоговый рейтинг объединяет развитие, качество и дисциплину с весами режима. Более высокий общий балл сам по себе не означает лучшую атаку. Для этой задачи сравни звёзды против равных TH, число атак и пропуски.")
    explanation = definition(text)
    if explanation:
        return AnalyticsResult(reply=explanation)
    if topic(text) not in {"plan", "bonus", "promotion", "kick", "demotion"}:
        if any(w in text for w in ("шутку", "пошути", "анекдот")):
            return AnalyticsResult(model_context={"format": "Короткая игровая шутка. Не приписывай реальные события участникам."})
        if text.startswith(("как проверить гипотезу", "предложи метод сравнения", "как спланировать эксперимент")):
            return AnalyticsResult(model_context={"format": "Предложи собственный способ проверки, гипотезы и альтернативные объяснения. Обсуждай будущий эксперимент, без утверждений о фактических результатах."})
    if text.startswith(("справка ", "что за ", "что такое ", "кто такой метатель")):
        return AnalyticsResult(reply=card(text))
    if reference_context := advice_context(text, previous):
        from app.knowledge import retrieve
        evidence = await asyncio.to_thread(retrieve,text)
        if evidence["matches"]:
            reference_context["catalogRevision"] = evidence["revision"]
            reference_context["gameReference"] += "\n" + "; ".join(
                f"{item['ru']}: {item['description']}" for item in evidence["matches"] if item.get("description"))

        if "groundedChoices" not in reference_context:
            from app.game_knowledge import TACTICS
            options = {"facts":reference_context["gameReference"]}
            for item in evidence["matches"]:
                if tactic := TACTICS.get(item["name"]):
                    options[f"tactic{len(options)}"] = tactic
            reference_context["groundedChoices"] = options
        return AnalyticsResult(model_context=reference_context,
                               state=previous if previous.get("army") else {})
    loadout = await army(text, previous, backend, bindings_store if private else None, group_id, user_id)
    if loadout:
        answer, state = loadout
        return AnalyticsResult(reply=answer, state=state)
    if any(w in text for w in ("как атаковать", "как работает механика")):
        return AnalyticsResult(model_context={"format": "Дай общий совет. Не выдумывай конкретные игровые характеристики, составы и цифры, если нет проверенной справки."})
    if text.startswith(("как работает ", "как играть через ", "зачем нужен ")):
        reference = card(text)
        if reference != "Такой объект в локальном справочнике не найден.":
            return AnalyticsResult(reply=reference)
    if previous.get("tags") and text.rstrip(" ?.!") in {"а по лвк", "а по кв", "почему он лучше"}:
        text = "сравни " + " ".join(previous["tags"]).casefold() + " " + text
    if previous.get("tags") and "за прошлый месяц" in text:
        mode = previous.get("mode") or "war"
        facts = await backend(f"/analytics/previous-month?mode={mode}")
        lines = [f"Архив за {facts['month']} UTC (до 100 последних завершённых войн) · {'ЛВК' if mode == 'cwl' else 'КВ'}"]
        for tag in previous["tags"]:
            row = facts["players"].get(tag)
            if row:
                lines.append(f"{tag}: войн {row['wars']}, атаки {row['attacksUsed']}/{row['attacksPossible']}, "
                             f"звёзд {row['stars']}.")
            else:
                lines.append(f"{tag}: подтверждённых участий в архиве нет.")
        return AnalyticsResult(reply="\n".join(lines), state=previous)
    if previous.get("tags") and any(w in text for w in ("из них сильнее", "только атаки", "по обороне")):
        text = "сравни " + " ".join(previous["tags"]).casefold() + " " + text
    intent = topic(text)
    if "лвк" in text and ("прошл" in text or "текущ" in text) and "зв" in text:
        intent = "season"
    if text.startswith("а по "):
        intent = "profile"
    follow_up = previous.get("tags") and any(
        word in text
        for word in ("его", "него", "он ", "он?", "подробн", "истори", "динамик", "а если", "а без")
    )
    if intent is None and not follow_up and not ("#" in text or "лвк" in text):
        return AnalyticsResult()
    if intent is None:
        intent = "season" if "лвк" in text else "profile"
    sensitive = intent in {"plan", "bonus", "promotion", "kick", "demotion"}
    denied = AnalyticsResult(
        reply="Рекомендации доступны в личном чате главе и соруководителям. Для подтверждения своего аккаунта используй /bind #ТЕГ.",
        sensitive=True,
    )
    if sensitive:
        if intent == "plan" and private and not any(
            a.token_verified for a in await asyncio.to_thread(bindings_store.get_user_accounts, group_id, user_id)
        ):
            return AnalyticsResult(reply="Для просмотра состава в личке подтверди аккаунт через /bind.")
        if intent != "plan" and (not private or not await verified_leader(
            user_id=user_id,
            group_id=group_id,
            backend=backend,
            bindings_store=bindings_store,
        )):
            return denied
        if intent == "plan" and "кв" in text and "лвк" not in text:
            regular = await backend("/next-war?mode=war")
            team = (regular.get("categories") or {}).get("main", [])
            return AnalyticsResult(
                data={
                    "source": "selection",
                    "mode": "war",
                    "size": regular.get("lineupSize"),
                    "players": [
                        fields(
                            p,
                            "name",
                            "tag",
                            "townHallLevel",
                            "selectionScore",
                            "confidence",
                        )
                        for p in team
                    ],
                },
                sensitive=True,
            )
        if intent == "plan":
            plan = await plan_loader() if plan_loader else await backend("/cwl/planner")
            requested = re.search(
                r"(?:раунд\w*\s*([1-7])|([1-7])(?:-?[йюго]+)?\s*(?:раунд|войн))", text
            )
            words = ("перв", "втор", "трет", "четвер", "пят", "шест", "седьм")
            number = (
                int(requested.group(1) or requested.group(2))
                if requested
                else next(
                    (
                        i
                        for i, word in enumerate(words, 1)
                        if word in text.replace("ё", "е")
                    ),
                    plan.get("nextRound"),
                )
            )
            row = next(
                (r for r in plan.get("rounds", []) if r.get("number") == number), {}
            )
            return AnalyticsResult(
                data={
                    "source": "cwl/planner",
                    "season": plan.get("seasonId"),
                    "status": plan.get("status"),
                    "round": {**fields(
                        row,
                        "number",
                        "state",
                        "enemyName",
                        "rotation",
                        "enemySource",
                        "confirmedSchedule",
                        "enemyTownHalls",
                        "risk",
                        "expectedStars",
                        "expectedEnemyStars",
                    ), "lineup": [fields(p, "name", "tag", "townHallLevel", "expectedStars") for p in row.get("lineup", [])]},
                },
                sensitive=True,
            )
        analysis = await backend(
            "/next-war?mode=cwl" if intent == "bonus" else "/next-war?mode=war"
        )
        categories = analysis.get("categories") or {}
        rows = categories.get(intent, [])
        limits = (
            "Игровые сигналы для ручной проверки. Управленческие качества не измеряются. "
            "Отказ от войн допустим."
        )
        if intent == "demotion":
            # Use an existing discipline trigger. Titles alone have no performance threshold.
            rows = [
                p
                for p in categories.get("kick", [])
                if p.get("role") in {"admin", "coLeader"}
                and (p.get("missedWarsInARow") or 0) >= 3
            ]
            limits += (
                " Показаны старейшины и соруководители с тремя полностью пропущенными "
                "назначенными войнами подряд. Это повод обсудить участие; для решения "
                "о звании нужны сведения об исполнении обязанностей."
            )
        if intent == "promotion":
            limits += " Критерии: минимум три войны, вклад от 75 при покрытии от 50%, без серии пропусков. Назначение соруководителем требует отдельной оценки доверия."
        if intent == "bonus":
            season = analysis.get("cwlSeason") or {}
            rows = [
                p
                for p in rows
                if season.get("seasonId")
                and (p.get("cwlCurrent") or {}).get("seasonId") == season["seasonId"]
            ]
            return AnalyticsResult(
                data={
                    "source": "selection",
                    "category": intent,
                    "season": fields(season, "state", "seasonId", "partial"),
                    "candidates": [
                        fields(player_facts(p), "tag", "name", "cwlCurrent")
                        for p in rows[:8]
                    ],
                    "limits": "Предварительный отбор за текущий сезон: минимум три завершённые войны, качество от 75%, без пропусков при полных данных. Восемь звёзд относятся к основной награде.",
                },
                sensitive=True,
            )
        return AnalyticsResult(
            data={
                "source": "selection",
                "category": intent,
                "candidates": [
                    dict(
                        player_facts(p),
                        **fields(p, "role", "contributionScore", "missedWarsInARow"),
                    )
                    for p in rows[:8]
                ],
                "limits": limits,
            },
            sensitive=True,
        )
    if intent == "current_war":
        war = await backend("/war?regular_only=true")
        return AnalyticsResult(data={"source": "currentwar", **fields(war, "state", "teamSize", "startTime", "endTime"),
            **{side: fields(war.get(side) or {}, "name", "tag", "stars") for side in ("clan", "opponent")}})
    roster = await backend("/clan")
    members = roster.get("memberList") or []
    by_tag = {
        p["tag"]: p
        for p in members
        if isinstance(p, dict)
        and re.fullmatch(r"#[A-Z0-9]{2,16}", str(p.get("tag", "")))
    }
    if intent == "growth":
        days = 7 if "недел" in text else 30
        data = await backend(f"/analytics/growth?days={days}")
        return AnalyticsResult(
            data={
                **fields(data, "rankedBy", "days", "members"),
                "players": [
                    dict(p, name=by_tag[p["tag"]].get("name"))
                    for p in data.get("players", [])[:8]
                    if p["tag"] in by_tag
                ],
            }
        )
    if intent in {"wars", "defense", "equal"}:
        th = re.search(r"(?:th|тх)\s*(\d{1,2})", text)
        filters = []
        if intent == "wars" and ("проигра" in text or "поражени" in text):
            filters.append("losses=true")
        if th and intent != "wars":
            filters.append(f"town_hall={int(th.group(1))}")
        if "лвк" in text:
            filters.append("mode=cwl")
        elif re.search(r"\bкв\b", text):
            filters.append("mode=war")
        data = await backend(
            "/analytics/battles" + ("?" + "&".join(filters) if filters else "")
        )
        facts = fields(data, "completedWars", "from", "to", "mode", "observedTH")
        if intent == "wars":
            return AnalyticsResult(data={**facts, "recent": data.get("recent", [])})
        key, metric = (
            ("defense", "defenseIndex")
            if intent == "defense"
            else ("equalTHAttacks", "averageStars")
        )
        rows = [
            dict(row, **fields(by_tag[tag], "tag", "name", "townHallLevel"))
            for tag, row in data.get(key, {}).items()
            if tag in by_tag and row.get(metric) is not None
        ]
        descending = intent == "defense" or any(
            word in text for word in ("лучше", "лучший", "сильнее")
        )
        rows.sort(key=lambda r: (-r[metric] if descending else r[metric], r["tag"]))
        return AnalyticsResult(
            data={
                **facts,
                key: rows[:10],
                "source": "completed clan wars",
                "limits": "Порядок по наблюдаемому результату против равных TH. "
                "Малые выборки недостаточны для вывода о лучшем игроке.",
            }
        )

    # Resolve only roster tags. Never interpolate a name, callback value or model text into a route.
    explicit = set(re.findall(r"#[a-z0-9]+", text))
    if explicit - {tag.casefold() for tag in by_tag}:
        return AnalyticsResult(reply="Этот тег отсутствует в текущем составе клана.")
    mentioned = [
        tag
        for tag, p in by_tag.items()
        if tag.casefold() in explicit
        or (
            p.get("name")
            and re.search(
                r"(?<!\w)" + re.escape(normalize(p["name"])) + r"(?!\w)", text
            )
        )
    ]
    prior = [tag for tag in previous.get("tags", []) if tag in by_tag]
    tags = mentioned
    if (
        len(mentioned) > 1
        and not explicit
        and (
            len({by_tag[t]["name"].casefold() for t in mentioned}) != len(mentioned)
            or not any(w in text for w in ("сравни", "выше", "лучше"))
        )
    ):
        return AnalyticsResult(
            state={"pending": question[:500], "options": mentioned},
            choices=tuple((f"{by_tag[t]['name']} {t}", t) for t in mentioned),
            reply="Имя совпало у нескольких игроков. Выбери тег.",
        )
    if selected in by_tag and previous.get("pending"):
        tags = [selected]
    if (
        len(mentioned) == 1
        and prior
        and any(w in text for w in ("сравни", "его", "него"))
    ):
        tags = list(dict.fromkeys([prior[0], *mentioned]))
    own = any(s in text for s in ("мой", "моих", "моём", "моем", "у меня", "мои", "про меня"))
    mine = []
    if "сравни меня" in text and mentioned and private:
        accounts = await asyncio.to_thread(bindings_store.get_user_accounts, group_id, user_id)
        actor = next((a.coc_player_tag for a in accounts if a.token_verified and a.coc_player_tag in by_tag), None)
        if actor:
            tags = list(dict.fromkeys([actor, *mentioned]))
    if own and not mentioned:
        accounts = await asyncio.to_thread(
            bindings_store.get_user_accounts, group_id, user_id
        )
        mine = [a.coc_player_tag for a in accounts if a.token_verified and a.coc_player_tag in by_tag]
        if not mine:
            return AnalyticsResult(
                reply="Для анализа своего аккаунта сначала привяжи его через /bind."
            )
        if len(mine) == 1 or ("какой" in text and "лучше" in text):
            tags = mine
    named_query = re.search(r"(?:статистик\w* по|кто так(?:ой|ая)|ты знаешь|по игроку|про игрока)\s+\S", text)
    if "сравни" in text and len(tags) == 1:
        peer = tags[0]
        options = [tag for tag in by_tag if tag != peer]
        return AnalyticsResult(reply="Нашёл одного игрока. Выбери второго для сравнения.",
                               state={"tags":[peer], "pending":"Сравни его с", "options":options},
                               choices=tuple((by_tag[t].get("name") or t, t) for t in options))
    if named_query and not mentioned and not own:
        return AnalyticsResult(reply="Игрок с таким именем не найден в текущем составе клана.")
    if not tags and not own and prior and follow_up:
        tags = prior
    if not tags and (
        intent in {"profile", "battles"} or own or "сравни" in text or "выше" in text
    ):
        options = mine if own else list(by_tag)
        return AnalyticsResult(
            state={
                "pending": question[:500],
                "options": options,
                "names": [(by_tag[t].get("name") or t, t) for t in options],
            },
            choices=tuple((by_tag[t].get("name") or t, t) for t in options),
            reply="Выбери игрока или напиши его имя или тег.",
        )
    if intent == "battles":
        requested_mode = (
            "cwl" if "лвк" in text else "war" if re.search(r"\bкв\b", text) else None
        )
        reports = []
        for tag in tags[:2]:
            path = "/analytics/attacks/" + quote(tag, safe="")
            if requested_mode:
                path += "?mode=" + requested_mode
            record = await backend(path)
            reports.append(
                dict(
                    fields(
                        record,
                        "mode",
                        "warsWithPlayer",
                        "recordedAttacks",
                        "recentAttacks",
                    ),
                    tag=tag,
                    name=by_tag[tag].get("name"),
                )
            )
        return AnalyticsResult(
            data={"source": "completed clan wars", "players": reports},
            state={"tags": tags, "mode": requested_mode},
        )
    if intent == "season":
        facts = await backend("/cwl?current_only=true")
        summary = fields(facts, "state", "seasonId", "season", "partial", "missingWars")
        if facts.get("seasonId"):
            summary.update(
                fields(
                    facts,
                    "observedRounds",
                    "currentPlace",
                    "wins",
                    "losses",
                    "standingsComplete",
                    "ownScoreComplete",
                    "totalStars",
                )
            )
        current = facts.get("playerProgress") or {}
        for tag in tags:
            row = current.get(tag) or {}
            known = facts.get("seasonId") and row.get("seasonId") == facts["seasonId"]
            summary.setdefault("players", []).append(
                {
                    "tag": tag,
                    "name": by_tag[tag].get("name"),
                    "current": fields(
                        row,
                        "seasonId",
                        "stars",
                        "playedRounds",
                        "starsToEight",
                        "completedStars",
                        "partial",
                        "wars",
                        "missedAttacks",
                    )
                    if known
                    else None,
                }
            )
        if "прошл" in text:
            from datetime import date, timedelta
            api_month = str(facts.get("season") or str(facts.get("seasonId", "")).removeprefix("season:"))
            for player in summary.get("players", []):
                player["previous"] = {}
                try:
                    month = date.fromisoformat(api_month if len(api_month) == 10 else api_month + "-01").replace(day=1)
                    previous_month = (month - timedelta(days=1)).strftime("%Y-%m")
                    player["previous"] = await backend(
                        f"/analytics/cwl-stars/{previous_month}/{quote(player['tag'], safe='')}")
                except (ValueError, httpx.HTTPError, RuntimeError):
                    pass
        return AnalyticsResult(
            data={"source": "cwl", **summary, "baseRewardThreshold": 8},
            state={"tags": tags, "mode": "cwl"},
        )
    mode = (
        "cwl"
        if "лвк" in text or ("кв" not in text and previous.get("mode") == "cwl")
        else "war"
    )
    report = await backend(f"/next-war?mode={mode}")
    players = [p for p in report.get("clanRanking", []) if p.get("tag") in by_tag]
    if intent == "triples":
        key = "cwlHistory" if mode == "cwl" else "history"
        rows = []
        for p in players:
            record = p.get(key) or {}
            counts = [record.get(k) for k in ("threeStarsEqualOrHigher", "threeStarsDownhill", "threeStarsUnknownTarget")]
            used = record.get("attacksUsed")
            if type(used) is int and used > 0 and all(type(n) is int and n >= 0 for n in counts) and sum(counts) <= used:
                rows.append({**fields(p,"name","tag"),"triples":sum(counts),"attacksUsed":used})
        rows.sort(key=lambda r: (-r["triples"], r["tag"]))
        return AnalyticsResult(data={"source":"triples","mode":mode,"players":rows[:8]})
    picked = [p for p in players if p["tag"] in tags] if tags else players[:10]
    facts = {
        "question": question[:1500],
        "source": "selection",
        "mode": mode,
        "observedWarCount": report.get("observedWarCount"),
        "players": [player_facts(p) for p in picked[:8]],
    }
    if tags and any(w in text for w in ("нормально атаку", "хорошо атаку", "только атаки")):
        lines = []
        for p in facts["players"]:
            for key, label in (("history", "КВ"), ("cwlHistory", "ЛВК")):
                rec = p.get(key) or {}
                used, avg = rec.get("attacksUsed"), rec.get("averageStars")
                if type(used) is int and used > 0 and type(avg) in (int,float) and 0 <= avg <= 3:
                    lines.append(f"{p['name']} · {label}: {avg} ⭐ за атаку, использовано {used}/{rec.get('attacksPossible')}.")
        return AnalyticsResult(reply="\n".join(lines + ["Вывод ограничен наблюдаемыми войнами."]) if lines else "Подтверждённых атак для сравнения нет.", state={"tags":tags,"mode":mode})
    if tags:
        missing = [tag for tag in tags if not any(p["tag"] == tag for p in picked)]
        if missing:
            facts["missingRankingFor"] = missing
    if intent == "rating":
        facts["scoreMethod"] = (
            "Итог — сумма scoreComponents × scoreWeights / 100. Для дисциплины и качества "
            "сырое значение берётся из history (КВ) или cwlHistory (ЛВК). Поправка равна "
            "(значение × число войн + 50 × 3) / (число войн + 3). При отсутствии оценки "
            "нейтральные 50 в формуле не измеряют результат игрока."
        )
    if len(picked) == 1:
        target = picked[0]
        peers = [
            p
            for p in players
            if p.get("townHallLevel") == target.get("townHallLevel") and p is not target
        ]
        scores = [
            p["selectionScore"]
            for p in peers
            if isinstance(p.get("selectionScore"), (int, float))
        ]
        facts["sameTH"] = {
            "otherAccountsWithScore": len(scores),
            "meanScore": round(sum(scores) / len(scores), 1) if scores else None,
        }
    without_donations = re.search(
        r"без (?:уч[её]та )?донат|не учитыва(?:ть|я) донат", text
    )
    if without_donations:
        facts["donationsExcluded"] = True
        for row in facts["players"]:
            row.pop("donations", None)
        facts["scoreNote"] = (
            "Веса боевого рейтинга переданы в scoreWeights. Донат не входит в эту формулу."
        )
    if intent == "profile" and tags and not without_donations:
        details = []
        days = (
            0
            if "всё время" in text or "все время" in text
            else (30 if "месяц" in text else 7)
        )
        for tag in tags[:2]:
            encoded = quote(tag, safe="")

            async def read_optional(path):
                try:
                    record = await backend(path)
                except (httpx.HTTPError, TimeoutError, RuntimeError):
                    return {}
                return record if isinstance(record, dict) else {}

            progress, defense, raids = await asyncio.gather(
                read_optional(f"/progress/{encoded}?days={days}"),
                read_optional(f"/defense/{encoded}"),
                read_optional(f"/raid-history/{encoded}"),
            )
            ranked = progress.get("ranked") or {}
            raid_trend = raids.get("trend") or []
            details.append(
                {
                    "tag": tag,
                    "progress": fields(
                        progress,
                        "comparisonDay",
                        "snapshotDay",
                        "snapshotCount",
                        "historyAvailable",
                        "changes",
                        "metricChanges",
                        "metricComparisonDay",
                    ),
                    "ranked": {
                        **fields(
                            ranked,
                            "tier",
                            "modes",
                            "war",
                            "groupRates",
                            "available",
                            "groupTrophies",
                            "legendRank",
                        ),
                        "recentSeasons": (ranked.get("seasons") or [])[:3],
                    },
                    "defense": fields(
                        defense, "attacksReceived", "equalTHAttacks", "defenseIndex"
                    ),
                    "raids": {
                        **fields(
                            raids,
                            "observedSeasons",
                            "participations",
                            "attacks",
                            "available",
                            "gold",
                            "goldPerAttack",
                        ),
                        "firstObservedParticipation": raid_trend[0].get("start")
                        if raid_trend
                        else None,
                        "lastObservedParticipation": raid_trend[-1].get("start")
                        if raid_trend
                        else None,
                    },
                }
            )
        facts["limits"] = (
            "Донат и результаты боёв подтверждают отдельные действия, а не время последнего входа. "
            "Рейдовое золото без сведений о целях не определяет качество атак. Источники "
            "рейтинговых боёв могут пересекаться; не суммируй их. Пустой набор означает нет данных."
        )
        facts["details"] = details
    return AnalyticsResult(data=facts, state={"tags": tags[:8], "mode": mode})
