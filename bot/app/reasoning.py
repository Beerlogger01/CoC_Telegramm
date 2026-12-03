"""Task-specific evidence selection before player search and language generation."""
import re

from app.game_knowledge import CATALOG

WORDS = dict(zip("один одна две два трое три четыре пять шесть семь восемь девять десять".split(),
                 (1,1,2,2,3,3,4,5,6,7,8,9,10)))


def exercise(text):
    numbers = re.sub(r"\b("+"|".join(WORDS)+r")\b", lambda m: str(WORDS[m[1]]), text)
    score = re.search(r"\b(\d{1,3})\s*[:–]\s*(\d{1,3})\b", numbers)
    if score:
        ours, enemy = map(int, score.groups())
        wins = re.search(r"(\d+)\s+(?:войн|побед|бо[яе])", numbers)
        if wins and "бонус" in numbers and "выигр" in numbers and ours > enemy:
            return f"{wins[1]} × ({ours} + 10 за победу) = {int(wins[1])*(ours+10)} очков ЛВК."
        if "разруш" in text and ("если" in text or "кто" in text):
            if ours == enemy:
                return "Звёзды равны. Побеждает сторона с большим процентом разрушения. При равном разрушении — ничья."
            return f"Побеждает сторона с {max(ours,enemy)} звёздами. Разрушение решает только при равенстве звёзд."
    players = re.search(r"(\d+) игрок", numbers)
    triples = re.search(r"(\d+) (?:сделали |взяли )?трипл", numbers)
    doubles = re.search(r"(\d+) (?:взяли |сделали )?(?:по )?2 звезд", numbers.replace("ё","е"))
    if players and triples and doubles and "лвк" in text:
        size, a, b = [int(m[1]) for m in (players, triples, doubles)]
        if a+b > size:
            return "Число атак превышает число игроков при одной атаке в ЛВК."
        left = size-a-b
        return (f"Осталось {left} атак, прибавка до {3*left} звёзд. Если все атаковали разные базы, "
                f"сейчас {3*a+2*b}, потолок {3*a+2*b+3*left}. При повторах нужен лучший результат на каждой базе.")
    return None


def local_fact(text):
    if match := re.search(r"\b(?:тх|th|ратуш\w*)\s*(\d+)\b", text):
        if int(match[1]) > CATALOG["maxTH"]:
            return f"В установленном справочнике последняя ратуша — TH{CATALOG['maxTH']}. Для TH{match[1]} данных нет."
    if ("заходил" in text or "вход" in text or "онлайн" in text) and ("последн" in text or "когда" in text):
        return "Точного времени входа CoC API не передаёт. Можно посмотреть наблюдаемые атаки и изменения аккаунта."
    if "арми" in text and any(w in text for w in ("использовал", "атаковал", "нападал")):
        return "В записи военной атаки есть атакующий, цель, звёзды и разрушение. Состав использованной армии API не раскрывает."
    if any(w in text for w in ("пушк", "пушки", "пушек", "построек")) and any(w in text for w in ("на базе", "у игрока", "каждой", "каждого")):
        return "Профиль API не раскрывает уровни отдельных построек этой базы. В справочнике есть общие характеристики по уровням."
    return exercise(text)


def round_task(text, previous):
    context = previous.get("subject") == "cwl" or "лвк" in text
    if "соперник" in text or "противник" in text:
        if "следующ" in text and ("лвк" in text or "кв" not in text):
            return "scout"
    if context and ("против них" in text or "кого поставить" in text):
        return "team"
    if "лвк" in text and any(w in text for w in ("как дела", "как у нас", "как ид", "положение", "что у нас", "что по")):
        return "overview"
    if "кв" in text.split() and "лвк" not in text:
        return None
    if context or "оставш" in text or "почему мы проигрываем" in text or "кажется мы проебали" in text:
        if "трипл" in text and ("если" in text or "оставш" in text):
            return "ceiling"
        if "кто" in text and any(w in text for w in ("не атаковал", "не ударил", "остал")):
            return "unused"
        if any(w in text for w in ("плохо атак", "почему проигр", "почему мы проигр", "проебали", "говно атак")):
            return "performance"
    return None


def explain_round(data, task):
    live = data.get("liveRound") or {}
    states = data.get("roundStates") or {}
    lines = []
    if task == "overview":
        place = data.get("currentPlace")
        lines.append(f"Место по доступной таблице: {place or 'неизвестно'}.")
        if states:
            lines.append(f"Завершено {states['warEnded']}, в бою {states['inWar']}, подготовка {states['preparation']}.")
        if data.get("standingsPartial"):
            lines.append("Часть результатов группы недоступна.")
    if not live:
        return " ".join(lines + ["Активный раунд ЛВК не подтверждён."])
    own, enemy = live["own"], live["enemy"]
    def show(value):
        return "?" if value is None else value
    lines.append(f"Против {enemy.get('name') or 'неизвестного клана'} · {show(own['score'])}:{show(enemy['score'])}.")
    if task == "unused" and "unused" in own:
        return " ".join(lines + ["Остались атаки: " + (", ".join(own["unused"]) or "все использованы") + "."])
    if "unused" in own and "unused" in enemy:
        lines.append(f"Осталось атак у нас {len(own['unused'])}, у них {len(enemy['unused'])}.")
    else:
        lines.append("Детали атак неполны.")
    if task == "ceiling":
        a, b = own.get("maximum"), enemy.get("maximum")
        if a is None or b is None:
            lines.append("Для потолка нужны составы и результаты по каждой базе.")
        else:
            lines.append(f"При триплах по целям с наибольшим добором потолки {a}:{b}.")
            lines.append("Наш максимум выше их потолка." if a>b else
                         "При равных максимумах решает разрушение." if a==b else
                         "Соперник ещё может обойти наш максимум.")
    if task == "performance":
        for hit in sorted(own.get("attacks", []), key=lambda h:h["stars"])[:4]:
            lines.append(f"{hit['name']}: {hit['stars']} ⭐, TH{show(hit['th'])} → TH{show(hit['targetTH'])}.")
        lines.append("Это результаты текущего боя. До конца раунда оставшиеся атаки доступны.")
    return "\n".join(lines)


def needs_round_interpretation(text, previous):
    """Offer read-only round tools for ambiguous follow-ups about the match."""
    if previous.get("subject") != "cwl":
        return False
    return bool(re.search(r"\b(?:шанс\w*|догн\w*|отыгр\w*|успе\w*|резерв\w*|добра\w*|вою\w*|выигр\w*|обгон\w*|побед\w*|отстава\w*)\b", text))
