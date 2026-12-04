"""Equipment upgrade and ore-income scenarios from the reviewed local tables."""

import math
import re

from app.knowledge import matches, record
from app.catalog_db import DATABASE
import sqlite3
import json
import zlib
from contextlib import closing

ORES = ("shiny_ore", "glowy_ore", "starry_ore")
LABELS = ("блестящей", "светящейся", "звёздной")


def equipment_budget(name, start, target, stock=None, income=None):
    item = record("equipment", name)
    rows = {r["level"]: r for r in item.get("levels", [])}
    if start not in rows or target not in rows or start > target:
        raise ValueError(f"Допустимые уровни предмета: 1–{max(rows, default=0)}.")
    total = dict.fromkeys(ORES, 0)
    for level in range(start, target):
        cost = rows.get(level, {}).get("upgrade_cost") or {}
        if any(type(cost.get(k)) is not int or cost[k] < 0 for k in ORES):
            raise ValueError("Для промежуточного уровня нет проверенной цены.")
        for k in ORES:
            total[k] += cost[k]
    result = {
        "total": total,
        "blacksmith": rows[target].get("required_blacksmith_level"),
        "th": rows[target].get("required_townhall"),
        "days": None,
    }
    if stock is not None:
        deficit = {k: max(0, total[k] - stock[k]) for k in ORES}
        result["deficit"] = deficit
        if not any(deficit.values()):
            result["days"] = 0
        elif income is not None and all(not deficit[k] or income[k] > 0 for k in ORES):
            times = {
                k: math.ceil(deficit[k] / income[k]) if deficit[k] else 0 for k in ORES
            }
            result["days"] = max(times.values())
            result["limiting"] = [k for k in ORES if times[k] == result["days"]]
    return result


def ore_answer(query):
    if "бонус" in query.casefold():
        th = re.search(r"(?:th|тх|ратуш\w*)\s*(\d{1,2})\b", query, re.I)
        if th:
            with closing(
                sqlite3.connect(
                    DATABASE.resolve().as_uri() + "?mode=ro&immutable=1", uri=True
                )
            ) as db:
                for (blob,) in db.execute(
                    "SELECT payload FROM object WHERE kind='star_bonus'"
                ):
                    row = json.loads(zlib.decompress(blob))
                    if row["townhall_level"] == int(th[1]):
                        reward = row["resources"]
                        return (
                            f"Звёздный бонус TH{th[1]} за одно получение: "
                            + ", ".join(
                                f"{reward[k]} {label}" for k, label in zip(ORES, LABELS)
                            )
                            + " руды. Сезонные и временные множители не включены."
                        )
        return "Укажи TH из каталога, например /ore бонус TH16."
    items = matches(query, "equipment")
    levels = re.search(
        r"(?:\bс\s+)?(?:уровня\s+)?(\d{1,2})\s*(?:→|->|[-–]|до|на)\s*(?:уровня\s+)?(\d{1,2})\b",
        query,
        re.I,
    )
    if len(items) != 1 or not levels:
        return "Укажи один предмет и уровни: /ore Ледяная стрела 1–3. Для срока добавь «запас 0/0/0 доход 100/5/1» (блестящая/светящаяся/звёздная за день)."

    def vector(label):
        match = re.search(
            label + r"\s+(\d{1,9})/(\d{1,9})/(\d{1,9})(?!\d)", query, re.I
        )
        if label in query.casefold() and not match:
            raise ValueError(
                f"Поле «{label}» требует трёх неотрицательных целых чисел через /."
            )
        return dict(zip(ORES, map(int, match.groups()))) if match else None

    item = items[0]
    try:
        result = equipment_budget(
            item["name"],
            int(levels[1]),
            int(levels[2]),
            vector("запас"),
            vector("доход"),
        )
    except ValueError as exc:
        return str(exc)
    total = result["total"]
    answer = (
        f"{item['ru']} · ур. {levels[1]} → {levels[2]}\n"
        + ", ".join(f"{total[k]} {l}" for k, l in zip(ORES, LABELS))
        + " руды."
    )
    if result["blacksmith"] and result["th"]:
        answer += f" Кузница ур. {result['blacksmith']}, минимум TH{result['th']} по таблице уровня."
    row = record("equipment", item["name"])
    begin, end = (
        next(v for v in row["levels"] if v["level"] == int(level))
        for level in levels.groups()
    )
    changes = []
    for key, label in (
        ("hitpoints", "здоровье"),
        ("dps", "урон/с"),
        ("heal_on_activation", "лечение при активации"),
    ):
        if (
            isinstance(begin.get(key), int)
            and isinstance(end.get(key), int)
            and end[key] != begin[key]
        ):
            changes.append(f"{label} {begin[key]} → {end[key]}")
    if changes:
        answer += "\nПо карточке: " + ", ".join(changes) + "."
    if "deficit" in result:
        answer += (
            "\nОсталось собрать: "
            + "/".join(str(result["deficit"][k]) for k in ORES)
            + "."
        )
    if result.get("limiting"):
        answer += (
            " Срок ограничивает поступление "
            + ", ".join(LABELS[ORES.index(k)] for k in result["limiting"])
            + " руды."
        )
    if result["days"] is not None:
        answer += f" При указанном запасе и поступлениях: {result['days']} дн."
    else:
        answer += " Для срока нужен известный запас и достаточный доход по каждому дефицитному ресурсу."
    return answer


def upgrade_answer(query):
    """Price a sequential upgrade in the snapshot, before discounts and boosts."""
    if ";" in query:
        return project_plan(query)
    try:
        job = upgrade_job(query)
    except ValueError as exc:
        return str(exc)
    if job is None:
        return ore_answer(query)
    return (
        f"{job['label']}\n{job['cost']} {job['resource']}. "
        f"Последовательно: {duration_text(job['seconds'])}, без ускорений и скидок."
    )


def duration_text(seconds):
    days, remainder = divmod(seconds, 86400)
    hours, seconds = divmod(remainder, 3600)
    minutes, seconds = divmod(seconds, 60)
    return f"{days} д {hours} ч {minutes} мин {seconds} с"


def upgrade_job(query):
    level = re.search(r"(\d{1,3})\s*(?:→|->|[-–]|до|на)\s*(\d{1,3})\b", query, re.I)
    items = matches(query)
    if not level or not items:
        raise ValueError(
            "Укажи название и уровни, например /upgrade Военный лагерь 1–3."
        )
    if len(items) > 1:
        exact = [
            i
            for i in items
            if any(i[k].casefold() in query.casefold() for k in ("name", "ru"))
        ]
        if len(exact) != 1:
            raise ValueError("Уточни объект: " + ", ".join(i["ru"] for i in items))
        items = exact
    item = items[0]
    if item["kind"] == "equipment":
        return None
    obj = record(item["kind"], item["name"], item["id"])
    rows = {r["level"]: r for r in obj.get("levels", [])}
    start, target = map(int, level.groups())
    if not (start in rows and target in rows and start < target):
        raise ValueError("Проверь начальный и конечный уровни по /guide.")
    building = item["kind"] in {"buildings", "traps"}
    cost, duration = (
        ("build_cost", "build_time") if building else ("upgrade_cost", "upgrade_time")
    )
    steps = [rows.get(n + int(building), {}) for n in range(start, target)]
    if not obj.get("upgrade_resource") or any(
        type(r.get(k)) is not int or r[k] < 0 for r in steps for k in (cost, duration)
    ):
        raise ValueError(
            "Для одного из переходов отсутствует стоимость, ресурс или время."
        )
    resource = {
        "Elixir": "эликсира",
        "Gold": "золота",
        "Dark Elixir": "тёмного эликсира",
    }.get(obj["upgrade_resource"], obj["upgrade_resource"])
    return {
        "label": f"{item['ru']} · ур. {start} → {target}",
        "id": item["id"],
        "kind": item["kind"],
        "resource": resource,
        "cost": sum(r[cost] for r in steps),
        "seconds": sum(r[duration] for r in steps),
        "th": rows[target].get("required_townhall"),
    }


def project_plan(query):
    """Schedule independent upgrades by the player's priority and concurrent facilities."""
    parts = [part.strip() for part in query.split(";")]
    header = re.fullmatch(
        r"(?:план\s+)?(?:th|тх)\s*(\d{1,2})\s+строител\w*\s+(\d)", parts[0], re.I
    )
    if (
        not header
        or not 1 <= int(header[1]) <= 19
        or not 1 <= int(header[2]) <= 6
        or not 1 <= len(parts) - 1 <= 10
    ):
        return "Пример: /upgrade TH12 строителей 2; Военный лагерь 1–3; Варвар 1–4. До десяти отдельных целей в порядке приоритета."
    lanes = {"builder": [0] * int(header[2]), "lab": [0], "pets": [0]}
    pools = {
        "troops": "lab",
        "spells": "lab",
        "heroes": "builder",
        "buildings": "builder",
        "traps": "builder",
        "pets": "pets",
    }
    totals, seen, lines = {}, set(), []
    for part in parts[1:]:
        try:
            job = upgrade_job(part)
        except ValueError as exc:
            return f"«{part}»: {exc}"
        if not job or job["kind"] not in pools:
            return "Для этой цели нет подтверждённой очереди. Снаряжение рассчитывается отдельно через /ore."
        if job["id"] in seen:
            return "Объедини этапы одного объекта в одну цель."
        seen.add(job["id"])
        if job["th"] is None or job["th"] > int(header[1]):
            return f"{job['label']}: доступность на указанной ратуше не подтверждена."
        slots = lanes[pools[job["kind"]]]
        i = slots.index(min(slots))
        start_time = slots[i]
        slots[i] += job["seconds"]
        lines.append(f"{job['label']} · старт через {duration_text(start_time)}")
        totals[job["resource"]] = totals.get(job["resource"], 0) + job["cost"]
    return "\n".join(
        lines
        + [
            "Всего: " + ", ".join(f"{n} {res}" for res, n in totals.items()),
            "Завершение через "
            + duration_text(max(max(times) for times in lanes.values()))
            + ". Сценарий предполагает доступные ресурсы, свободные очереди и выполненные требования зданий. Без скидок и ускорений.",
        ]
    )


def development_report(profile, build=None, *, durability=False):
    """Rank the next usable upgrades within a comparable resource and work queue."""
    from app.game_knowledge import CATALOG

    th = profile.get("townHallLevel")
    if type(th) is not int:
        return "В профиле нет подтверждённого уровня ратуши."
    metric, label = ("hitpoints", "здоровья") if durability else ("dps", "урона/с")
    roster = {}
    for item in CATALOG["items"]:
        if item.get("th", 100) <= th:
            roster[item["kind"], item["name"]] = item
    groups = {}
    for category in ("troops", "heroes"):
        for member in profile.get(category) or []:
            name, level = member.get("name"), member.get("level")
            if member.get("village", "home") != "home" or type(level) is not int:
                continue
            if build and category == "troops" and name not in build[3]:
                continue
            item = roster.get((category, name))
            if not item or (
                category == "troops"
                and item.get("building") not in {"Barracks", "Dark Barracks"}
            ):
                continue
            source = record(category, name, item["id"])
            levels = {r["level"]: r for r in source["levels"]}
            a, b = levels.get(level, {}), levels.get(level + 1, {})
            required = b.get("required_townhall")
            if (
                type(required) is not int
                or required > th
                or any(type(r.get(metric)) not in (int, float) for r in (a, b))
            ):
                continue
            count = build[3][name] if build and category == "troops" else 1
            gain = (b[metric] - a[metric]) * count
            cost, seconds = a.get("upgrade_cost"), a.get("upgrade_time")
            if (
                gain <= 0
                or type(cost) is not int
                or cost <= 0
                or type(seconds) is not int
                or seconds < 0
            ):
                continue
            kind = "лаборатория" if category == "troops" else "герой"
            resource = source.get("upgrade_resource")
            if not resource:
                continue
            groups.setdefault((kind, resource), []).append(
                (gain / cost, -seconds, item["ru"], level, gain, cost, count)
            )
    lines = [f"TH{th} · следующие улучшения по данным привязанного профиля."]
    if groups:
        lines.append(
            f"В каждой очереди и валюте — наибольшая прибавка {label} на единицу ресурса. При равенстве — более короткое улучшение."
        )
        for (kind, resource), rows in sorted(groups.items()):
            _, seconds, name, level, gain, cost, count = max(rows)
            lines.append(
                f"{kind}: {name} {level} → {level + 1}, +{gain:g} {label} "
                + (f"на {count} бойцов" if count > 1 else "на одного")
                + f", {cost} {resource}, {duration_text(-seconds)}."
            )
    else:
        lines.append(
            "Для следующего уровня нет сопоставимой положительной прибавки в доступных записях."
        )
    worn = {
        gear["name"]: gear["level"]
        for hero in profile.get("heroes") or []
        for gear in hero.get("equipment") or []
        if gear.get("name") and type(gear.get("level")) is int
    }
    for name, level in sorted(worn.items()):
        item = roster.get(("equipment", name))
        if not item or not 1 <= level < item["levels"]:
            continue
        price = equipment_budget(name, level, level + 1)
        if type(price["th"]) is int and price["th"] <= th:
            lines.append(
                f"Надето: {item['ru']} {level} → {level + 1}. Руда: "
                + "/".join(str(price["total"][k]) for k in ORES)
                + " (блестящая/светящаяся/звёздная)."
            )
    lines.append(
        "Это сравнение табличных характеристик. Перед стартом проверь уровни лаборатории, кузницы и занятость героев в войне."
    )
    return "\n".join(lines)


async def account_development(
    query, previous, bindings, group_id, user_id, backend, private
):
    from urllib.parse import quote
    import asyncio

    if not private:
        return "Персональный план использует привязанные аккаунты. В личном чате отправь /upgrade мой план."
    accounts = [
        a
        for a in await asyncio.to_thread(bindings.get_user_accounts, group_id, user_id)
        if a.token_verified
    ]
    old = previous.get("army", {})
    index = 1 if "втор" in query.casefold() else old.get("account", 0)
    if not 0 <= index < len(accounts):
        return "Нужен подтверждённый аккаунт. Привяжи его через /bind или укажи уровни вручную в /upgrade."
    profile = await backend("/player/" + quote(accounts[index].coc_player_tag, safe=""))
    return await asyncio.to_thread(
        development_report,
        profile,
        old.get("build") if old.get("account", 0) == index else None,
        durability="здоров" in query.casefold(),
    )
