"""Small offline Home Village index and checked army recipes."""
import asyncio
import json
import re
from pathlib import Path
from urllib.parse import quote

CATALOG = json.loads((Path(__file__).parent / "data/game.json").read_text())
ITEMS = {item["name"]: item for item in CATALOG["items"]}
# Minimum TH, troop/spell capacity required, lineup and deployment notes.
RECIPES = (
    (16, 320, 11, {"Thrower": 10, "Root Rider": 4, "Healer": 4, "Wizard": 4, "Wall Breaker": 4},
     {"Rage Spell": 4, "Freeze Spell": 3},
     "Расчисти края магами. Всадниц отправь к стене, за ними метателей и целительниц. Ярость оставь на вход в центр."),
    (16, 320, 11, {"Thrower": 12, "Yeti": 4, "Healer": 4}, {"Rage Spell": 3, "Freeze Spell": 5},
     "Йети принимают первый огонь. Сначала расчисти фланги героями, затем выпускай метателей за йети. Заморозку береги для участка под перекрёстным огнём."),
    (15, 320, 11, {"Root Rider": 8, "Valkyrie": 12, "Healer": 4, "Wizard": 2},
     {"Rage Spell": 4, "Freeze Spell": 3},
     "Убери внешние постройки по бокам входа. За всадницами выпускай валькирий. Разнеси ярости по маршруту к центру."),
    (11, 260, 11, {"Electro Dragon": 7, "Balloon": 10}, {"Rage Spell": 4, "Freeze Spell": 3},
     "Ищи плотную застройку для цепной молнии. Шарами проверь подход, электродраконов направь в одну полосу. Против разреженной базы лучше другой состав."),
    (10, 240, 9, {"Bowler": 16, "Witch": 8, "Golem": 1, "Wizard": 4, "Wall Breaker": 1},
     {"Rage Spell": 2, "Jump Spell": 2, "Freeze Spell": 1},
     "Ведьм поставь по краям, голема и вышибал направь в центр. Прыжком свяжи отсеки, пока голем держит огонь."),
    (7, 200, 6, {"Dragon": 10}, {"Rage Spell": 3},
     "Двумя драконами зачисти края. Основную группу выпускай между ними со стороны ближайшей ПВО."),
    (9, 220, 9, {"Dragon": 9, "Balloon": 8}, {"Rage Spell": 3, "Freeze Spell": 3},
     "Драконами сними крайние постройки. Шары отправь за ними, когда оборона уже занята драконами."),
)
FAMILIES = {"метател": "Thrower", "thrower": "Thrower", "вышибал": "Bowler", "боулер": "Bowler",
            "электродракон": "Electro Dragon", "электрик": "Electro Dragon", "всадниц": "Root Rider", "дракон": "Dragon", "dragon": "Dragon", "йети": "Yeti", "ведьм": "Witch"}


TACTICS = {
    "Thrower": "Метатель достаёт наземные и воздушные цели с дистанции. Поставь перед группой наземный танк и расчисти края: если танк уйдёт вдоль стены, метатели останутся под огнём.",
    "Bowler": "Камень отскакивает за первой целью. Смотри, что стоит за передним рядом зданий. Против защиты за стенами вышибалам нужен проход и прикрытие.",
    "Electro Dragon": "Разряд переходит между близко стоящими целями. На разреженной базе цепочка обрывается: выбирай направление по расстоянию между зданиями.",
    "Healer": "Целительницы сопровождают наземную группу. Путь вдоль ПВО опасен даже тогда, когда танк впереди переживает обстрел.",
    "Root Rider": "Всадницы открывают путь сквозь стены. Сначала убери здания по краям, иначе наземная группа может обойти подготовленный вход.",
    "Balloon": "Шары выбирают защитные сооружения. При планировании следующей цели учитывай расположение соседней обороны.",
}

def find_item(text):
    text = text.casefold()
    for row in sorted(CATALOG["items"], key=lambda item: -len(item["ru"])):
        if any(re.search(r"(?<!\w)" + re.escape(row[k].casefold()) + r"(?!\w)", text) for k in ("name", "ru")):
            return row
    family = next((name for stem, name in FAMILIES.items() if stem in text), None)
    if family:
        return ITEMS.get(family)
    for stem, hero in (("королев", "Archer Queen"), ("хранител", "Grand Warden"),
                       ("варваров", "Barbarian King"), ("чемпион", "Royal Champion"),
                       ("принц миньон", "Minion Prince")):
        if stem in text:
            return ITEMS.get(hero)
    return None


def card(text):
    from app.catalog_db import lookup
    row = find_item(text)
    if not row or re.search(r"(?:уровень|ур\.?)\s*\d+$", text, re.I) or "/" in text or text.startswith(("раздел", "поля ", "перевод ")):
        result = lookup(text)
        if result:
            return result
        if "/" in text or re.search(r"(?:уровень|ур\.?)\s*\d+$", text, re.I):
            return "Для этого объекта и уровня нет точной записи. Укажи название из /guide разделы."
    if row:
        lines = [f"{row['ru']} · {row['name']}"]
        if "space" in row:
            lines.append(f"Мест: {row['space']}.")
        if "th" in row:
            lines.append(f"Открывается с TH{row['th']} при {row['building']} ур. {row['buildingLevel']}.")
        if hero := row.get("hero"):
            lines.append("Снаряжение героя: " + ITEMS.get(hero, {}).get("ru", hero) + ".")
        if row.get("kind") == "troops" and row.get("name") != "Healer":
            targets = [title for key, title in (("air", "воздух"), ("ground", "земля")) if row.get(key)]
            if targets:
                lines.append("Цели: " + ", ".join(targets) + ".")
        if row.get("levels"):
            lines.append(f"Уровней в справочнике: {row['levels']}.")
        for key, label in (("hitpoints", "Здоровье"), ("dps", "Урон в секунду")):
            if key in row:
                first, last = row[key]
                lines.append(f"{label} на первом и последнем уровне: {first} → {last}.")
        if row["name"] in TACTICS:
            lines.append(TACTICS[row["name"]])
        return " ".join(lines)
    return "Такой объект в локальном справочнике не найден."


def army_text(recipe):
    th, capacity, spell_capacity, troops, spells, tactics = recipe
    parts, fragments = [], []
    for group, units, limit, offset in (("u", troops, capacity, 4000000), ("s", spells, spell_capacity, 26000000)):
        used = sum(ITEMS[n]["space"] * count for n, count in units.items())
        if used > limit or any(ITEMS[n]["th"] > th for n in units):
            raise ValueError("Army exceeds its declared requirements")
        parts.append(", ".join(f"{count} × {ITEMS[n]['ru']}" for n, count in units.items()) + f" ({used} мест)")
        fragments.append(group + "-".join(f"{count}x{ITEMS[n]['id'] - offset}" for n, count in units.items()))
    return "\n".join(parts + [tactics, "https://link.clashofclans.com/en?action=CopyArmy&army=" + "".join(fragments)])


def advice_context(text, previous):
    """Provide compact, catalog-backed evidence for tactical language generation."""
    text = text.casefold().strip().rstrip("?.!…").strip()
    selected = previous.get("army", {}).get("recipe")
    if (type(selected) is int and 0 <= selected < len(RECIPES)
            and re.fullmatch(r"(?:а\s+)?(?:как\s+(?:(?:ей|ею|ими|этой армией)\s+(?:атаковать|играть)"
                             r"|(?:атаковать|играть)\s+(?:ей|ею|ими|этой армией))"
                             r"|как\s+(?:работает|использовать)\s+(?:эта|эту)\s+арми\w*"
                             r"|(?:объясни|расскажи)\s+тактику(?:\s+атаки)?)", text)):
        # No model-selected URLs or numbers: use the exact previous recipe.
        reference = army_text(RECIPES[selected]).rsplit("\n", 1)[0]
        return {"gameReference": reference,
                "format": "Объясни тактику именно этого состава. Не изменяй количество или виды войск и заклинаний."}
    family_question = any(text.startswith("почему " + stem) for stem in FAMILIES)
    if not (family_question or text.startswith(("как атаковать", "как играть", "как использовать",
                                                "как повысить уровень", "как прокачать"))):
        return {}
    if find_item(text):
        return {"gameReference": card(text),
                "format": "Опирайся на справку. Не выдумывай уровни, характеристики и составы; если сведений мало, скажи об этом."}
    return {}


async def army(text, previous, backend, bindings, group, user):
    text = text.casefold().strip().rstrip("?.!…").strip()
    old = previous.get("army", {})
    family_in_text = next((name for stem, name in FAMILIES.items() if stem in text), None)
    explicit = re.search(r"(?:тх|th|ратуш\w*)\s*(\d{1,2})(?!\d)", text)
    alternative = bool(re.fullmatch(
        r"(?:а\s+)?(?:арми\w*\s+)?(?:(?:скинь|дай|покажи|подбери)\s+)?"
        r"(?:друг(?:ую|ой|ая)\s*(?:арми\w*|вариант|состав)?|ещ[её]\s+(?:одну|вариант)|следующ(?:ую|ий)\s*(?:арми\w*|вариант)?)", text))
    account_follow = bool(re.fullmatch(
        r"(?:а\s+)?(?:теперь\s+)?(?:для\s+)?(?:моего\s+)?"
        r"(?:второго|основного)(?:\s+моего)?\s+аккаунта", text))
    th_follow = bool(re.fullmatch(
        r"(?:а\s+)?(?:теперь\s+)?(?:для\s+|на\s+|у меня\s+)?(?:тх|th|ратуш\w*)\s*\d{1,2}", text))
    family_follow = bool(family_in_text and re.fullmatch(
        r"(?:а\s+)?(?:теперь\s+)?(?:с|через)\s+[\w-]+(?:\s+[\w-]+)?", text))
    follow = bool(old and (alternative or account_follow or th_follow or family_follow))
    direct = bool(re.search(r"\b(?:арми\w*|микс\w*|сетап\w*|состав для атаки)\b", text))
    composition = any(word in text for word in ("состав", "войска", "пачку"))
    wants_loadout = bool(re.search(r"\b(?:чем атаковать|чем зайти|подбери войска)\b", text)
                         or (composition and family_in_text))
    # A previous army must not capture an unrelated player, ranking or war question.
    if not (follow or direct or wants_loadout):
        return None
    account = 1 if "втор" in text else old.get("account", 0) if follow and "основн" not in text else 0
    family = family_in_text or (old.get("family") if follow else None)
    state = {"family": family, "account": account}
    if not family and re.search(r"\b(?:с|из|через|на)\s+(?!тх|th|ратуш|войн|кв|лвк|атак)[а-яa-z]", text):
        return "Такого проверенного варианта пока нет. Есть составы с метателями, вышибалами и драконами.", {"army": state}
    th = int(explicit[1]) if explicit else old.get("th") if follow and account == old.get("account") else None
    availability = None
    label = ""
    manual = bool(explicit or (follow and old.get("manual") and account == old.get("account")
                               and "аккаунт" not in text))
    state["manual"] = manual
    if not manual:
        links = await asyncio.to_thread(bindings.get_user_accounts, group, user) if bindings else []
        links = [link for link in links if link.token_verified]
        if len(links) > account:
            profile = await backend("/player/" + quote(links[account].coc_player_tag, safe=""))
            th = profile.get("townHallLevel")
            label = str(profile.get("name") or links[account].coc_player_tag) + " · "
            if "troops" in profile and "spells" in profile:
                availability = {r["name"] for key in ("troops", "spells") for r in profile[key]
                                if r.get("village", "home") == "home" and r.get("level", 0) > 0}
        elif account and th is None:
            return "Второго подтверждённого аккаунта нет. Укажи TH вручную.", {"army": state}
    if not th:
        return "Для какой ратуши собрать армию? Напиши, например, TH16.", {"army": state}
    state["th"] = th
    choices = [r for r in RECIPES if th >= r[0] and (not family or family in r[3])
               and (availability is None or set(r[3]) | set(r[4]) <= availability)]
    if not choices:
        return f"Для TH{th} и этих войск у меня нет проверенного состава.", {"army": state}
    index = (old.get("index", -1) + 1) % len(choices) if follow and alternative else 0
    state["index"] = index
    state["recipe"] = RECIPES.index(choices[index])
    note = "Для этой заявки есть один вариант. " if follow and len(choices) == 1 else ""
    if th > CATALOG["maxTH"]:
        note += f"Справочник до TH{CATALOG['maxTH']}. Использую состав предыдущей ратуши. "
    return (f"{label}TH{th}. {note}Проверь вместимость своих лагерей и фабрик.\n"
            + army_text(choices[index])), {"army": state}
