"""Pack only support slots that meet the reference TH and observed account constraints."""

from app.game_knowledge import HALLS, ITEMS, army_text

# Each hero has a tactical role, one preferred pet and at most two compatible items.
AIR = (
    (
        "Grand Warden",
        "Electro Owl",
        ("Eternal Tome", "Healing Tome"),
        "сохрани воздушную группу под плотным огнём",
    ),
    (
        "Archer Queen",
        "Unicorn",
        ("Giant Arrow", "Healer Puppet"),
        "подготовь край для захода",
    ),
    (
        "Minion Prince",
        "Frosty",
        ("Dark Orb", "Henchmen Puppet"),
        "сопровождай воздушный заход",
    ),
    (
        "Barbarian King",
        "Mighty Yak",
        ("Rage Vial", "Earthquake Boots"),
        "сними внешние здания",
    ),
)
GROUND = (
    (
        "Archer Queen",
        "Unicorn",
        ("Invisibility Vial", "Healer Puppet"),
        "помоги зачистить фланг",
    ),
    (
        "Grand Warden",
        "Electro Owl",
        ("Eternal Tome", "Life Gem"),
        "проведи основную группу через центр",
    ),
    (
        "Barbarian King",
        "Mighty Yak",
        ("Earthquake Boots", "Rage Vial"),
        "открой путь наземной группе",
    ),
    (
        "Royal Champion",
        "Frosty",
        ("Seeking Shield", "Royal Gem"),
        "оставь для уцелевшей обороны",
    ),
)


def support(old):
    th = old["th"]
    build = old["build"]
    air = any(
        n in build[3] for n in ("Balloon", "Dragon", "Electro Dragon", "Lava Hound")
    )
    companions, equipment = old.get("companions"), old.get("equipment")
    slots, lines = [], []

    def unlocked(name, kind, owned):
        row = ITEMS.get(name, {})
        return (
            row.get("kind") == kind
            and row.get("th", 100) <= th
            and (owned is None or name in owned)
        )

    for name, pet, items, role in AIR if air else GROUND:
        if len(slots) >= HALLS[th]["heroSlots"] or not unlocked(
            name, "heroes", companions
        ):
            continue
        row = ITEMS[name]
        code = str(row["id"] - 28000000)
        labels = []
        if unlocked(pet, "pets", companions):
            labels.append(ITEMS[pet]["ru"])
            code += "p" + str(ITEMS[pet]["id"] - 73000000)
        gear = [
            ITEMS[n]
            for n in items
            if unlocked(n, "equipment", equipment) and ITEMS[n].get("hero") == name
        ]
        if gear:
            code += "e" + "_".join(str(g["id"] - 90000000) for g in gear)
            labels.extend(
                g["ru"] + (f" ур. {equipment[g['name']]}" if equipment else "")
                for g in gear
            )
        lines.append(
            f"{row['ru']} · {role}" + (" · " + ", ".join(labels) if labels else "")
        )
        slots.append(code)
    if not slots:
        return "Для этой ратуши и известных героев подходящей связки нет."
    link = (
        army_text(build).splitlines()[-1].replace("army=", "army=h" + "-".join(slots))
    )
    return "\n".join(
        [
            "Герои для выбранной армии. Подтверди в игре готовность героев и доступность предметов.",
            *lines,
            link,
        ]
    )


def reinforcements(old):
    th = old["th"]
    limits = HALLS[th]
    available = old.get("available")
    air = any(n in old["build"][3] for n in ("Dragon", "Balloon", "Electro Dragon"))
    name = "Stone Slammer" if air else "Log Launcher"
    lines = [
        f"При максимальной крепости TH{th}: до {limits['ccTroopCapacity']} мест войск, "
        f"{limits['ccSpellCapacity']} заклинаний и {limits['ccSiegeCapacity']} осадных машин. Уровень своей крепости проверь в игре."
    ]
    if (
        limits["siegeCapacity"]
        and ITEMS[name]["th"] <= th
        and (available is None or name in available)
    ):
        lines.append(
            f"Своя осада: {ITEMS[name]['ru']}. "
            + (
                "Отправь вдоль цепочки защиты."
                if air
                else "Направь по линии стен к центру."
            )
        )
    cc = "Balloon" if air else "Wizard"
    count = limits["ccTroopCapacity"] // ITEMS[cc]["space"]
    if count:
        lines.append(
            f"Вариант запроса подкрепления: {count} × {ITEMS[cc]['ru']}. Наличие у донора неизвестно."
        )
    return "\n".join(lines)
