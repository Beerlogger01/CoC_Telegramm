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
    (9, 220, 9, {"Lava Hound": 2, "Balloon": 28, "Minion": 10},
     {"Rage Spell": 3, "Haste Spell": 3},
     "Сначала наметь путь от одной ПВО к другой. Гончие идут перед шарами, шары выпускай группами по защите. Миньонов оставь на зачистку."),
    (9, 220, 9, {"Dragon": 9, "Balloon": 8}, {"Rage Spell": 3, "Freeze Spell": 3},
     "Драконами сними крайние постройки. Шары отправь за ними, когда оборона уже занята драконами."),
    (12, 280, 11, {"Yeti":8,"Witch":8,"Wizard":8,"Wall Breaker":4}, {"Rage Spell":3,"Jump Spell":1,"Freeze Spell":3},
     "Расчисти оба края магами. Йети принимают первый огонь, ведьмы заходят следом. Открой переход через стену, ярость используй в центре, заморозку сохрани для плотного огня."),
    (5, 135, 2, {"Giant":12,"Wall Breaker":4,"Wizard":12,"Archer":19}, {"Lightning Spell":2},
     "Проверь ловушки одним гигантом. Открой проход стенобоями, заведи гигантов под огонь и выпускай магов позади. Лучниц сохрани на внешние здания."),
    (2, 30, 0, {"Giant":3,"Archer":10,"Barbarian":5}, {},
     "Гиганты отвлекают оборону. Выпусти лучниц за ними, варварами зачисти открытые здания."),
    (1, 20, 0, {"Barbarian":20}, {}, "Направь основную группу с одной стороны, оставь несколько варваров для крайних зданий."),
)
# Fully upgraded Home Village camps, excluding Clan Castle reinforcements.
LIMITS = json.loads((Path(__file__).parent / "data/army-limits.json").read_text())
HALLS = {int(level): row for level, row in LIMITS["townHalls"].items()}
CAMP_CAPACITY = (0, *(HALLS[th]["troopCapacity"] for th in sorted(HALLS)))
FAMILIES = {"миньон": "Minion", "шаров": "Balloon", "шара": "Balloon", "шары": "Balloon", "balloon": "Balloon", "гончи": "Lava Hound", "гонч": "Lava Hound", "метател": "Thrower", "thrower": "Thrower", "вышибал": "Bowler", "боулер": "Bowler",
            "электродракон": "Electro Dragon", "электрик": "Electro Dragon", "всадниц": "Root Rider", "дракон": "Dragon", "dragon": "Dragon", "йети": "Yeti", "ведьм": "Witch"}


TACTICS = {
    "Thrower": "Метатель достаёт наземные и воздушные цели с дистанции. Поставь перед группой наземный танк и расчисти края: если танк уйдёт вдоль стены, метатели останутся под огнём.",
    "Bowler": "Камень отскакивает за первой целью. Смотри, что стоит за передним рядом зданий. Против защиты за стенами вышибалам нужен проход и прикрытие.",
    "Electro Dragon": "Разряд переходит между близко стоящими целями. На разреженной базе цепочка обрывается: выбирай направление по расстоянию между зданиями.",
    "Healer": "Целительницы сопровождают наземную группу. Путь вдоль ПВО опасен даже тогда, когда танк впереди переживает обстрел.",
    "Root Rider": "Всадницы открывают путь сквозь стены. Сначала убери здания по краям, иначе наземная группа может обойти подготовленный вход.",
    "Balloon": "Шары выбирают защитные сооружения. При планировании следующей цели учитывай расположение соседней обороны.",
}

EQUIPMENT_RU = {row["name"].casefold(): row["ru"] for row in CATALOG["items"] if row["kind"] == "equipment"}


def equipment_name(name):
    name = str(name or "?")
    return EQUIPMENT_RU.get(name.casefold(), name)


def find_item(text):
    text = text.casefold()
    for row in sorted(CATALOG["items"], key=lambda item: -len(item["ru"])):
        if any(re.search(r"(?<!\w)" + re.escape(row[k].casefold()) + r"(?!\w)", text) for k in ("name", "ru")):
            return row
    for stem, hero in (("королев", "Archer Queen"), ("хранител", "Grand Warden"),
                       ("варваров", "Barbarian King"), ("чемпион", "Royal Champion"),
                       ("принц миньон", "Minion Prince")):
        if stem in text:
            return ITEMS.get(hero)
    family = next((name for stem, name in FAMILIES.items() if stem in text), None)
    return ITEMS.get(family)


def card(text):
    from app.catalog_db import lookup
    from app.knowledge import th_card
    if limits := th_card(text):
        return limits
    row = find_item(text)
    if not row or re.search(r"(?:уровень|ур\.?)\s*\d+$", text, re.I) or "/" in text or text.startswith(("раздел", "поля ", "перевод ")):
        result = lookup(text)
        if result:
            return result
        if "/" in text or re.search(r"(?:уровень|ур\.?)\s*\d+$", text, re.I):
            return "Для этого объекта и уровня нет точной записи. Укажи название из /guide разделы."
    if not row:
        from app.knowledge import matches
        candidates = matches(text)
        if len(candidates) == 1:
            row = candidates[0]
        elif candidates:
            return "Какой объект имеешь в виду? " + ", ".join(item["ru"] for item in candidates)
    if row:
        lines = [f"{row['ru']} · {row['name']}"]
        if "space" in row:
            lines.append(f"Мест: {row['space']}.")
        if "th" in row:
            if row["kind"] == "equipment":
                hero_th = ITEMS.get(row.get("hero"), {}).get("th", 0)
                lines.append(f"По таблице: кузница ур. {row['buildingLevel']}, с учётом героя минимум TH{max(hero_th,row['th'])}. Наличие предмета проверь в профиле.")
            else:
                lines.append(f"Открывается с TH{row['th']} при {row['building']} ур. {row['buildingLevel']}.")
        if hero := row.get("hero"):
            lines.append("Снаряжение героя: " + ITEMS.get(hero, {}).get("ru", hero) + ".")
        if row.get("building") == "Squad Barracks":
            from app.knowledge import record
            squad = record("troops", row["name"]).get("squad", {})
            by_id = {v["id"]: v["ru"] for v in CATALOG["items"]}
            lines.append("Состав отряда: " + ", ".join(
                f"{m['count']} × {by_id.get(m['troop_id'], m['troop_id'])}" for m in squad.get("members", [])) + ".")
            if squad.get("uses_player_troop_levels"):
                lines.append("Уровни бойцов берутся с аккаунта.")
            if "space" not in row:
                supplement = LIMITS["squadHousing"].get(str(row["id"] - 4000000))
                lines.append(f"В Clash Armies указано {supplement} мест. В основной таблице значение отсутствует."
                             if supplement else "Вместимость не указана в снимке.")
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
    if th not in HALLS or not 1 <= capacity <= CAMP_CAPACITY[th] or not 0 <= spell_capacity <= HALLS[th]["spellCapacity"]:
        raise ValueError("Invalid camp or spell capacity for this TH")
    parts, fragments = [], []
    for group, units, limit, offset in (("u", troops, capacity, 4000000), ("s", spells, spell_capacity, 26000000)):
        if not units:
            if group == "u":
                raise ValueError("Empty army")
            continue
        kind = "troops" if group=="u" else "spells"
        if any(n not in ITEMS or ITEMS[n]["kind"]!=kind or ITEMS[n].get("building")=="Workshop"
               or type(count) is not int or count<=0 for n,count in units.items()):
            raise ValueError("Invalid unit or count")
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
        reference = army_text(previous["army"].get("build") or RECIPES[selected]).rsplit("\n", 1)[0]
        tactic = previous["army"].get("build", RECIPES[selected])[-1]
        return {"gameReference": reference,"groundedChoices":{"tactics":tactic,"lineup":reference},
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
    named = find_item(text) if any(w in text for w in ("отряд","squad","сквад")) else None
    squad = named if named and named.get("building") == "Squad Barracks" else None
    if named and not squad and any(w in text for w in ("отряд","squad","сквад")):
        from app.knowledge import matches
        candidates = [i for i in matches(text,"troops") if i.get("building")=="Squad Barracks"]
        if len(candidates)==1:
            squad = candidates[0]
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
        r"(?:а\s+)?(?:теперь\s+|давай\s+)?(?:с|через)\s+[\w-]+(?:\s+[\w-]+)?", text))
    capacity_query = "вместимост" in text and ("арм" in text or "лагер" in text)
    remove_hounds = bool(old and "без гонч" in text)
    if old.get("build") and any(w in text for w in ("снаряж","экипиров","какие герои","питом")):
        from app.army_support import support
        return support(old), previous
    if old.get("build") and any(w in text for w in ("осадн","подкреплен","крепост")):
        from app.army_support import reinforcements
        return reinforcements(old), previous
    if old.get("build") and text.startswith(("замени ", "заменить ")):
        parts = re.fullmatch(r"замени(?:ть)? (\d{1,2}|пять|два|три) (.+?) на (.+)", text)
        if not parts:
            return "Укажи количество и замену, например: замени 5 шаров на миньонов.", previous
        def unit(label):
            row = find_item(label)
            return row["name"] if row and row["kind"] == "troops" else None
        amount = {"пять":5, "два":2, "три":3}.get(parts[1]) or int(parts[1])
        old_unit, new_unit = unit(parts[2]), unit(parts[3])
        th, cap, factory, original, spells, tactic = old["build"]
        if not old_unit or not new_unit or amount < 1 or original.get(old_unit,0) < amount:
            return "Не нашёл такую замену в справочнике или в выбранном составе. Укажи оба войска.", previous
        if ITEMS[new_unit].get("building") not in {"Dark Barracks", "Barracks", "Squad Barracks", "Workshop"}:
            return "Для этой замены не подтверждены обычные условия тренировки.", previous
        if not ITEMS[new_unit].get("th") or ITEMS[new_unit]["th"] > th or not ITEMS[new_unit].get("space"):
            return "Для этой ратуши доступность замены не подтверждена.", previous
        if old.get("available") is not None and new_unit not in old["available"]:
            return "В открытых войсках профиля такой замены нет.", previous
        units = original.copy()
        units[old_unit] -= amount
        if not units[old_unit]:
            del units[old_unit]
        free = cap - sum(ITEMS[n]["space"]*q for n,q in units.items())
        specified = re.match(r"(\d+|пять|три|два)\s+",parts[3])
        if specified:
            value = specified[1]
            qty = int(value) if value.isdecimal() else {"пять":5,"три":3,"два":2}[value]
            if qty * ITEMS[new_unit]["space"] > free:
                return "Точное количество не помещается. Исходный состав сохранён.", previous
        else:
            qty = free // ITEMS[new_unit]["space"]
        if ITEMS[new_unit].get("building") == "Squad Barracks":
            return "Для отряда есть карточка /guide. Лимит отрядов и импорт этой комбинации пока не проверены.", previous
        if ITEMS[new_unit].get("building") == "Workshop":
            return "Осадная машина занимает отдельный слот.", previous
        if not qty:
            return "Для замены не хватает мест.", previous
        units[new_unit] = units.get(new_unit,0) + qty
        build = (th,cap,factory,units,spells,"Пользовательская замена. Проверь маршрут и прикрытие войск перед атакой.")
        return army_text(build), {"army":{**old,"build":build}}
    if old.get("build") and "мест осталось" in text:
        _, capacity, _, units, _, _ = old["build"]
        free = capacity - sum(ITEMS[n]["space"]*count for n,count in units.items())
        return f"В расчёте для полностью улучшенных лагерей свободно {free} мест.", previous
    follow = remove_hounds or bool(old and (alternative or account_follow or th_follow or family_follow))
    direct = bool(re.search(r"\b(?:арми\w*|микс\w*|сетап\w*|состав для атаки)\b", text))
    composition = any(word in text for word in ("состав", "войска", "пачку"))
    wants_loadout = bool(re.search(r"\b(?:чем атаковать|чем зайти|подбери войска)\b", text)
                         or (composition and family_in_text))
    # A previous army must not capture an unrelated player, ranking or war question.
    if not (follow or direct or wants_loadout or capacity_query):
        return None
    if not squad and any(w in text for w in ("отряд","squad","сквад")):
        return "Какой отряд использовать? Укажи название, например Balloon Squad.", previous
    account = 1 if "втор" in text else old.get("account", 0) if follow and "основн" not in text else 0
    family = family_in_text or (old.get("family") if follow else None)
    state = {"family": family, "account": account}
    if not capacity_query and not family and not squad and re.search(r"\b(?:с|из|через|на)\s+(?!тх|th|ратуш|войн|кв|лвк|атак)[а-яa-z]", text):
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
            if "heroEquipment" in profile:
                state["equipment"] = {x["name"]: x["level"] for x in profile["heroEquipment"] if x.get("level",0)>0}
            if "heroes" in profile and "troops" in profile:
                state["companions"] = [x["name"] for x in profile["heroes"]+profile["troops"] if x.get("level",0)>0]
            if "troops" in profile and "spells" in profile:
                availability = {r["name"] for key in ("troops", "spells") for r in profile[key]
                                if r.get("village", "home") == "home" and r.get("level", 0) > 0}
        elif account and th is None:
            return "Второго подтверждённого аккаунта нет. Укажи TH вручную.", {"army": state}
    if not th:
        return "Для какой ратуши собрать армию? Напиши, например, TH16.", {"army": state}
    state["th"] = th
    if not 1 <= th < len(CAMP_CAPACITY):
        return f"В справочнике ратуши до TH{CATALOG['maxTH']}. Для этого уровня состав неизвестен.", {"army":state}
    cap = CAMP_CAPACITY[th]
    if capacity_query:
        return (f"TH{th}: {cap} мест по таблице Clash Armies. " +
                ("В прежней таблице Troubley указано 360. Сверь лимит в игре. " if th >= 18 else "") +
                "Фактические уровни лагерей игрока API не передаёт."), {"army":state}
    if remove_hounds:
        family = "Balloon"
    words = re.findall(r"[а-яёa-z]+", text)
    wanted = {next(name for stem,name in FAMILIES.items() if stem in word)
              for word in words if any(stem in word for stem in FAMILIES)}
    if remove_hounds:
        wanted = {"Balloon"}
    forbidden = {name for stem, name in FAMILIES.items() if re.search(r"без\s+" + re.escape(stem), text)}
    wanted -= forbidden
    if family in forbidden:
        family = None
    if squad:
        from app.knowledge import record
        members = record("troops",squad["name"])["squad"]["members"]
        by_id = {i["id"]:i["name"] for i in CATALOG["items"]}
        needed = {by_id[m["troop_id"]]:m["count"] for m in members}
        if (squad.get("th",100)>th or not squad.get("space") or
                LIMITS["squadHousing"].get(str(squad["id"]-4000000)) != squad["space"] or
                (availability is not None and squad["name"] not in availability)):
            return "Для этой заявки уровень, вместимость или доступность отряда не подтверждены двумя таблицами и условиями аккаунта.", {"army":state}
        if squad["space"] > sum(ITEMS[n]["space"]*q for n,q in needed.items()):
            return "Замена группой бойцов повышает расход мест. Проверенного варианта нет.", {"army":state}
        family = None
        wanted = set(needed)
    choices = [r for r in RECIPES if th >= r[0] and (not family or family in r[3]) and wanted <= r[3].keys()
               and not forbidden.intersection(r[3]) and (not remove_hounds or "Lava Hound" not in r[3])
               and (not squad or all(r[3].get(n,0)>=q for n,q in needed.items()))
               and (availability is None or set(r[3]) | set(r[4]) <= availability)]
    spaced = any(w in text for w in ("разреж","рассредоточ","далеко друг от друга"))
    dense = not spaced and any(w in text for w in ("плотн","близко друг к другу"))
    wants_air = bool(re.search(r"воздушн\w* (?:арми|состав|атак)|(?:арми|состав)\w* (?:воздушн|по воздуху)",text))
    wants_ground = bool(re.search(r"наземн\w* (?:арми|состав|атак)|(?:арми|состав)\w* (?:наземн|по земле)",text))
    if spaced:
        choices = [r for r in choices if "Electro Dragon" not in r[3]]
    if wants_air != wants_ground:
        def aerial(recipe):
            return bool(recipe[3].keys() & {"Electro Dragon","Dragon","Balloon","Lava Hound"})
        choices = [r for r in choices if aerial(r)==wants_air]
    if not choices:
        return f"Для TH{th} и этих войск у меня нет проверенного состава.", {"army": state}
    # Prefer archetypes developed for the highest eligible TH for an unrestricted request.
    if not family:
        choices.sort(key=lambda r:r[0], reverse=True)
    if dense:
        choices.sort(key=lambda r:"Electro Dragon" not in r[3])
    index = (old.get("index", -1) + 1) % len(choices) if follow and alternative else 0
    state["index"] = index
    state["recipe"] = RECIPES.index(choices[index])
    recipe = choices[index]
    units = dict(recipe[3])
    if squad:
        for unit, qty in needed.items():
            units[unit] -= qty
            if units[unit] == 0:
                del units[unit]
        units[squad["name"]] = 1
    remaining = cap - sum(ITEMS[n]["space"]*qty for n,qty in units.items())
    # Preserve the recipe's troop proportions as camps grow.
    scalable = [n for n in units if n in recipe[3]]
    spaces = {ITEMS[n]["space"] for n in scalable}
    reachable = {0}
    for size in range(1, remaining + 1):
        if any(size - space in reachable for space in spaces):
            reachable.add(size)
    remaining = max(reachable)
    while remaining:
        allowed = [n for n in scalable if remaining - ITEMS[n]["space"] in reachable]
        unit = min(allowed,key=lambda n: ((units[n]+1)/recipe[3][n], -ITEMS[n]["space"], n))
        units[unit] += 1
        remaining -= ITEMS[unit]["space"]
    state["available"] = sorted(availability) if availability is not None else None
    tactic = recipe[5]
    if squad:
        tactic += f" Вместо одной группы тех же бойцов выпускай {squad['ru'].lower()}. Остальные группы сохраняют свою роль."
    state["build"] = (th, cap, recipe[2], units, recipe[4], tactic)
    state["family"] = family
    note = "Для этой заявки есть один вариант. " if follow and len(choices) == 1 else ""
    if spaced:
        note += "Для описанной разреженной базы исключил армии, которым нужна цепная молния. "
    if dense and "Electro Dragon" in units:
        note += "По описанию здания стоят близко: это условие для цепного разряда. "
    if label and availability is None:
        note += "Профиль не раскрыл полный список войск и заклинаний. Это сценарий по TH. "
    if th >= 18:
        note += "План использует консервативный лимит 352 по Clash Armies. "
    return (f"{label}TH{th}. {note}Проверь вместимость своих лагерей и фабрик.\n"
            + army_text(state["build"])), {"army": state}
