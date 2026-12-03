"""Plain-text factual replies. Only backend observations and deterministic projections enter these templates."""

from datetime import datetime, timezone
from math import isfinite


NA = "нет данных"


def number(value, maximum=None):
    if type(value) not in (int, float) or not isfinite(value) or value < 0:
        return NA
    return NA if maximum is not None and value > maximum else str(round(value, 2))


def name(row):
    return str(row.get("name") or row.get("tag") or "Игрок")[:50].replace("\n", " ")


def stamp(raw):
    try:
        date = datetime.strptime(raw, "%Y%m%dT%H%M%S.%fZ").replace(tzinfo=timezone.utc)
        return date.strftime("%d.%m %H:%M UTC")
    except (ValueError, TypeError):
        return NA


def profile(row):
    lines = [
        f"{name(row)} {row.get('tag', '')} · TH {number(row.get('townHallLevel'))} · опыт {number(row.get('expLevel'))}",
        f"Профиль CoC: {row.get('league') or NA} · военные звёзды за всё время: {number(row.get('warStars'))}.",
    ]
    for key, label in (("history", "Архив обычных КВ"), ("cwlHistory", "Прошлые ЛВК")):
        r = row.get(key) or {}
        used, possible = r.get("attacksUsed"), r.get("attacksPossible")
        quality = number(r.get("qualityPct"), 100)
        if quality != NA and type(used) is int and used > 0 and type(possible) is int and used <= possible:
            quality += "%"
        else:
            quality = NA
        lines.append(
            f"{label}: войн {number(r.get('wars'))}, атак {number(used, possible if type(possible) is int else None)}/{number(possible)}. "
            f"Расчётное качество: {quality}."
        )
        if r:
            lines.append(f"Средние звёзды за атаку: {number(r.get('averageStars'), 3)}. "
                         f"Цели ниже / равные / выше TH: " + " / ".join(
                             number(r.get(key)) for key in ("lowerTH", "equalTH", "higherTH")))
    now = row.get("cwlCurrent") or {}
    if now.get("seasonId"):
        rounds = now.get("playedRounds")
        max_stars = rounds * 3 if type(rounds) is int and 0 <= rounds <= 7 else 21
        lines.append(
            f"ЛВК {now['seasonId']}: {number(now.get('stars'), max_stars)} звёзд, сыграно раундов {number(now.get('playedRounds'), 7)}. "
            + ("Данные неполные. " if now.get("partial") else "")
            + "Порог полной личной доли — 8 звёзд."
        )
    else:
        lines.append("Текущая ЛВК: нет подтверждённых данных.")
    if row.get("selectionScore") is not None:
        lines.append(f"Расчётный рейтинг: {number(row['selectionScore'], 100)}.")
    return lines


def render(data):
    source = data.get("source")
    lines = []
    mode = (
        "ЛВК"
        if data.get("mode") == "cwl"
        else "КВ"
        if data.get("mode") == "war"
        else "КВ и ЛВК"
    )
    players = data.get("players", [])
    if source == "currentwar":
        state = data.get("state")
        if state == "notInWar":
            return "По данным CoC, текущей обычной КВ нет."
        own, enemy = data["clan"], data["opponent"]
        if (
            state not in {"preparation", "inWar", "warEnded"}
            or not own.get("tag")
            or not enemy.get("tag")
        ):
            return "Текущая обычная КВ: подтверждённых данных нет."
        limit = 3 * data["teamSize"] if type(data.get("teamSize")) is int else None
        phase = {
            "preparation": "подготовка",
            "inWar": "идёт бой",
            "warEnded": "завершена",
        }[state]
        return (
            f"Обычная КВ · CoC currentwar · {phase}"
            + f"\n{name(own)} — {name(enemy)}: {number(own.get('stars'), limit)} — {number(enemy.get('stars'), limit)}."
            + f"\nНачало {stamp(data.get('startTime'))}, конец {stamp(data.get('endTime'))}."
        )
    if source == "selection" and "players" in data and "size" not in data:
        lines = [f"Профиль и архив клана · рейтинг {mode}"]
        if data.get("missingRankingFor"):
            lines.append("Нет данных рейтинга: " + ", ".join(data["missingRankingFor"]))
        for p in players:
            lines.extend(profile(p))
        if not players:
            lines.append(NA)
        for detail in data.get("details", [])[:2]:
            progress = detail.get("progress") or {}
            if progress.get("snapshotDay"):
                lines.append(
                    f"{detail['tag']} · развитие {progress.get('comparisonDay') or NA} — "
                    f"{progress['snapshotDay']}, снимков {number(progress.get('snapshotCount'))}."
                )
                for k, label in (
                    ("expLevel", "Опыт"),
                    ("townHallLevel", "TH"),
                    ("warStars", "Военные звёзды"),
                ):
                    diff = (progress.get("changes") or {}).get(k)
                    if isinstance(diff, dict):
                        lines.append(
                            f"{label}: {number(diff.get('from'))} → {number(diff.get('to'))}."
                        )
            defense = detail.get("defense") or {}
            if defense.get("defenseIndex") is not None:
                lines.append(
                    f"Защита против равной TH: индекс {number(defense['defenseIndex'], 100)}, "
                    f"атак по базе {number(defense.get('equalTHAttacks'))}."
                )
            ranked = detail.get("ranked") or {}
            raids = detail.get("raids") or {}
            if ranked.get("recentSeasons"):
                last = ranked["recentSeasons"][0]
                lines.append(
                    f"{detail['tag']} · рейтинговый сезон {last.get('id', NA)}: место {number(last.get('place'))}."
                )
            if raids.get("participations"):
                lines.append(
                    f"Рейды {detail['tag']}: участий {number(raids['participations'])}, атак {number(raids.get('attacks'))}."
                )
        if data.get("scoreMethod"):
            for p in players[:2]:
                weights = p.get("scoreWeights") or {}
                components = p.get("scoreComponents") or {}
                labels = {
                    "discipline": "дисциплина",
                    "strength": "сила",
                    "quality": "качество",
                    "role": "звание",
                }
                terms = [
                    f"{label} {number(components[k], 100)} × {number(weights[k], 100)}%"
                    for k, label in labels.items()
                    if k in components and k in weights
                ]
                if terms:
                    lines.append(name(p) + ": " + " + ".join(terms))
    elif source == "triples":
        lines = [f"Тройки в архиве {mode} · по числу атак на 3 звезды"]
        lines += [
            f"{name(p)}: {p['triples']} из {p['attacksUsed']} атак." for p in players
        ] or [NA]
    elif source == "cwl/planner":
        r = data.get("round") or {}
        lines = [
            f"Прогноз планировщика · {data.get('season') or NA} · раунд {number(r.get('number'))}",
            "Соперник: " + str(r.get("enemyName") or NA),
            "Состав: " + (", ".join(name(p) for p in r.get("lineup", [])) or NA),
            f"Прогноз звёзд по модели состава: {number(r.get('expectedStars'), 45)} — {number(r.get('expectedEnemyStars'), 45)}.",
        ]
    elif source == "cwl":
        lines = [
            f"ЛВК · данные группы CoC · сезон {data.get('season') or NA}",
            f"Наблюдаемые раунды: {number(data.get('observedRounds'), 7)}. "
            f"Звёзды клана: {'не менее ' if data.get('ownScoreComplete') is False or data.get('partial') else ''}{number(data.get('totalStars'))}.",
            *(["Таблица группы неполная; точное место не подтверждено."] if data.get("standingsComplete") is False else []),
        ]
        for p in players:
            current = p.get("current") or {}
            lines.append(
                f"{name(p)}: {number(current.get('stars'))} звёзд, сыграно {number(current.get('playedRounds'), 7)} раундов."
            )
            if "previous" in p:
                old = p["previous"]
                lines.append(f"Прошлая ЛВК {old.get('season') or NA}: в архиве подтверждено "
                             f"{number(old.get('observedStars'), 21)} звёзд, наблюдаемых раундов {number(old.get('observedRounds'), 7)}.")
    elif "candidates" in data or (source == "selection" and "size" in data):
        lines = [
            "Рекомендация по данным подбора клана",
            data.get("limits", "Решение за руководством."),
        ]
        for p in data.get("candidates", players):
            r = p.get("cwlCurrent") or {}
            lines.append(
                f"{name(p)}: "
                + (
                    f"{number(r.get('stars'))} звёзд за текущую ЛВК"
                    if data.get("category") == "bonus"
                    else f"рейтинг {number(p.get('selectionScore'), 100)}, пропущено войн подряд {number(p.get('missedWarsInARow'))}"
                )
            )
        if not data.get("candidates", players):
            lines.append("Подтверждённых кандидатов нет.")
    elif "rankedBy" in data:
        lines = [
            f"Изменение уровня опыта за {number(data.get('days'))} дней · снимки профиля"
        ]
        lines += [
            f"{name(p)}: +{number(p['delta'].get('expLevel'))}, снимков {number(p.get('samples'))} ({p.get('first')} — {p.get('last')})."
            for p in players
        ] or [NA]
    elif "recent" in data:
        lines = ["Последние завершённые войны · архив клана"]
        for w in data["recent"]:
            a, b = w["clan"], w["opponent"]
            lines.append(
                f"{stamp(w.get('ended'))} · {name(a)} — {name(b)}: {number(a.get('stars'))} — {number(b.get('stars'))}."
            )
        if not data["recent"]:
            lines.append(NA)
    elif "equalTHAttacks" in data or "defense" in data:
        lines = [f"Архив {mode} · {stamp(data.get('from'))} — {stamp(data.get('to'))}"]
        for r in data.get("defense", data.get("equalTHAttacks", [])):
            lines.append(
                f"{name(r)}: "
                + (
                    f"индекс защиты {number(r.get('defenseIndex'), 100)}, атак по базе {number(r.get('equalTHAttacks'))}"
                    if "defense" in data
                    else f"в среднем {number(r.get('averageStars'), 3)} звезды за атаку, атак {number(r.get('samples'))}"
                )
            )
        if len(lines) == 1:
            lines.append(NA)
    elif source == "completed clan wars":
        lines = ["Архив атак клана"]
        for p in players:
            lines.append(
                f"{name(p)}: записано атак {number(p.get('recordedAttacks'))} за {number(p.get('warsWithPlayer'))} войн."
            )
            for a in p.get("recentAttacks", [])[:4]:
                lines.append(
                    f"• {number(a.get('stars'), 3)} зв. · война завершилась {stamp(a.get('ended'))}"
                )
    report = "\n".join(lines) or "Подтверждённых данных нет."
    if len(report) > 3700:
        report = report[:3660].rsplit("\n", 1)[0] + "\n… Остальные записи доступны в меню."
    return report


def interpretations(data):
    """Eligible conclusions are derived from the same observation set as the report."""
    options = {"coverage": "Вывод ограничен доступными наблюдениями. Для проверки динамики нужны сопоставимые бои за несколько периодов."}
    mode = "cwlHistory" if data.get("mode") == "cwl" else "history"
    players = data.get("players", [])
    if len(players) == 2:
        for field, label, ceiling in (("averageStars", "средним звёздам за атаку", 3),
                                      ("qualityPct", "качеству атак с поправкой на цель", 100),
                                      ("reliabilityPct", "доле использованных атак", 100)):
            records = [p.get(mode) or {} for p in players]
            values = [r.get(field) for r in records]
            if any(number(v, ceiling) == NA for v in values) or values[0] == values[1]:
                continue
            if any(not r.get("attacksPossible") for r in records):
                continue
            hi = int(values[1] > values[0])
            options[field] = (f"По {label} в этой выборке впереди {name(players[hi])}: "
                              f"{values[hi]} против {values[1-hi]} у {name(players[1-hi])}. "
                              "Для решения по составу сравни также сложность целей и число назначенных атак.")
    if data.get("source") == "currentwar" and data.get("state") == "inWar":
        options["live"] = "Бой продолжается. При планировании следующей атаки учитывай оставшиеся удары и доступные цели."
    return options
