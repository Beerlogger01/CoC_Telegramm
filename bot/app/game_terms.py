"""Vocabulary shared by Telegram routing and the local model."""

import re
import unicodedata

TERMS = {
    "кв": "клановая война",
    "лвк": "Лига войн кланов",
    "тх": "ратуша",
    "трипл": "атака на три звезды",
    "двушка": "атака на две звезды",
    "зеркало": "соперник с тем же номером на карте войны",
    "деф": "оборона",
    "донат": "пожертвования войск и заклинаний",
    "фарм": "сбор ресурсов",
    "пуш": "продвижение по рейтингу",
    "рейд": "атака в столице клана",
    "кк": "крепость клана",
    "рашер": "игрок, ускоряющий рост ратуши в ущерб другим улучшениям",
    "раш": "ускоренное развитие ратуши",
    "фулл": "полная прокачка для данной ратуши",
    "герои": "особые боевые единицы",
    "снаряжение": "предметы, определяющие способности героя",
}


def normalize(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    for alias, term in (("cwl", "лвк"), ("cw", "кв"), ("th", "тх")):
        text = re.sub(rf"\b{alias}\b", term, text)
    return text


def definition(text):
    if re.search(r"что (такое|значит)|расшифруй|расшифровка", text):
        return "\n".join(
            f"{term.upper()} — {value}."
            for term, value in TERMS.items()
            if re.search(rf"\b{term}\b", text)
        )
    return ""
