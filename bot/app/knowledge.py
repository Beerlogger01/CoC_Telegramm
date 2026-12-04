"""Small name index over the pinned Home Village snapshot; inflate only matched objects."""

import json
import re
import sqlite3
import zlib
from contextlib import closing
from difflib import SequenceMatcher
from functools import lru_cache

from app.catalog_db import DATABASE
from app.game_knowledge import CATALOG, FAMILIES


def tokens(text):
    return re.findall(r"[\w]+", text.casefold().replace("ё", "е"))


# Common inflections in RU catalog names: ледяная/ледяной, стрела/стрелы.
@lru_cache(maxsize=1536)
def stem(word):
    if re.fullmatch(r"[а-я]+", word) and len(word) >= 5:
        return re.sub(
            r"(?:ыми|ими|ого|его|ому|ему|ами|ями|ая|яя|ой|ый|ий|ую|юю|ые|ие|ов|ей|ом|ем|ы|и|а|у|е|я)$",
            "",
            word,
        )
    return word


TRANSLIT = str.maketrans(
    dict(
        zip(
            "абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
            (
                "a",
                "b",
                "v",
                "g",
                "d",
                "e",
                "yo",
                "zh",
                "z",
                "i",
                "y",
                "k",
                "l",
                "m",
                "n",
                "o",
                "p",
                "r",
                "s",
                "t",
                "u",
                "f",
                "kh",
                "ts",
                "ch",
                "sh",
                "shch",
                "",
                "y",
                "",
                "e",
                "yu",
                "ya",
            ),
        )
    )
)


@lru_cache(maxsize=1)
def index():
    rows = []
    for item in CATALOG["items"]:
        aliases = [
            item["name"],
            item["ru"],
            item["ru"].casefold().translate(TRANSLIT),
            str(item["id"]),
        ]
        if not all(tokens(alias) for alias in aliases):
            aliases = [alias for alias in aliases if tokens(alias)]
        aliases.extend(stem for stem, name in FAMILIES.items() if name == item["name"])
        rows.append((item, [tokens(alias) for alias in aliases]))
    return rows


def matches(query, kind=None):
    words = tokens(query)[:100]
    found = []
    for item, aliases in index():
        if kind and item["kind"] != kind:
            continue
        best = 0
        for alias in aliases:
            length = len(alias)
            for i, word in enumerate(words):
                if word[:2] != alias[0][:2] or i + length > len(words):
                    continue
                phrase = words[i : i + length]
                if phrase == alias:
                    best = max(best, 2 + length / 100)
                elif all(
                    not a.isdecimal()
                    and not b.isdecimal()
                    and min(len(a), len(b)) >= 4
                    and a[:3] == b[:3]
                    and (
                        stem(a) == stem(b)
                        or SequenceMatcher(None, a, b).ratio() >= 0.76
                    )
                    for a, b in zip(alias, phrase)
                ):
                    best = max(best, 1 + length / 100)
        if best:
            found.append((best, item))
    found.sort(key=lambda hit: (-hit[0], hit[1]["id"]))
    return [item for _, item in found[:5]]


@lru_cache(maxsize=40)
def record(kind, name, object_id=None):
    with closing(
        sqlite3.connect(DATABASE.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    ) as db:
        rows = db.execute(
            "SELECT payload FROM object WHERE kind=? AND name=?",
            (kind, name.casefold()),
        )
        for (blob,) in rows:
            obj = json.loads(zlib.decompress(blob))
            if obj.get("village", "home") == "home" and (
                object_id is None or obj["_id"] == object_id
            ):
                return obj
    return {}


@lru_cache(maxsize=256)
def localized_info(tid):
    if not tid:
        return ""
    with closing(
        sqlite3.connect(DATABASE.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    ) as db:
        row = db.execute(
            "SELECT payload FROM translation WHERE tid=?", (tid,)
        ).fetchone()
    return json.loads(zlib.decompress(row[0])).get("RU", "") if row else ""


def retrieve(query):
    level = re.search(r"(?:уров(?:ень|ня|не)|ур\.?)\s*(\d{1,3})\b", query, re.I)
    results = []
    for item in matches(query)[:3]:
        obj = record(item["kind"], item["name"], item["id"])
        fact = {
            k: item[k]
            for k in ("id", "name", "ru", "kind", "th", "hero", "space", "levels")
            if k in item
        }
        if obj.get("squad"):
            fact["squad"] = obj["squad"]
        fact["description"] = (
            localized_info((obj.get("TID") or {}).get("info"))
            or str(obj.get("info", ""))
        )[:300]
        if level:
            row = next(
                (r for r in obj.get("levels", []) if r.get("level") == int(level[1])),
                None,
            )
            fact["levelData"] = row
            if row:
                fact["levelData"] = {
                    k: v
                    for k, v in row.items()
                    if k not in {"variants", "unlocks", "TID"}
                }
                if "unlocks" in row:
                    fact["newBuildings"] = [x["name"] for x in row["unlocks"]][:20]
        results.append(fact)
    return {"revision": CATALOG["revision"], "village": "home", "matches": results}


def format_facts(evidence):
    lines = []
    for item in evidence["matches"]:
        title = f"{item['ru']} · {item['name']}"
        details = []
        if "space" in item:
            details.append(f"{item['space']} мест")
        if "th" in item:
            if item["kind"] == "equipment":
                details.append(
                    f"требование кузницы по таблице — TH{item['th']}, требуется открытый герой и сам предмет"
                )
            else:
                details.append(f"с TH{item['th']}")
        if "levelData" in item:
            row = item["levelData"]
            details.append(
                json.dumps(row, ensure_ascii=False) if row else "уровня нет в снимке"
            )
        if squad := item.get("squad"):
            by_id = {row["id"]: row["ru"] for row in CATALOG["items"]}
            details.append(
                ", ".join(
                    f"{m['count']} × {by_id.get(m['troop_id'], m['troop_id'])}"
                    for m in squad["members"]
                )
            )
        if item.get("description"):
            details.append(item["description"])
        lines.append(title + " · " + " · ".join(details))
    return "\n".join(lines)


def reference(query):
    evidence = retrieve(query)
    if not evidence["matches"]:
        return {}
    facts = format_facts(evidence)
    return {
        "gameReference": facts,
        "catalogRevision": evidence["revision"],
        "groundedChoices": {"facts": facts},
    }


@lru_cache(maxsize=19)
def town_hall_caps(th):
    """Review raw level requirements once per TH; no account or cross-village data."""
    caps = []
    with closing(
        sqlite3.connect(DATABASE.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    ) as db:
        for kind, blob in db.execute(
            "SELECT kind,payload FROM object WHERE kind IN ('buildings','traps','troops','spells','heroes','pets','equipment','guardians')"
        ):
            obj = json.loads(zlib.decompress(blob))
            if obj.get("village", "home") != "home":
                continue
            levels = [
                v["level"]
                for v in obj.get("levels", [])
                if type(v.get("required_townhall")) is int
                and v["required_townhall"] <= th
                and v["level"] > 0
            ]
            if obj["name"] == "Town Hall":
                levels = [n for n in levels if n <= th]
            if levels:
                caps.append((kind, obj["_id"], max(levels)))
    return tuple(caps)


def th_card(query):
    match = re.fullmatch(
        r"(?:лимиты|пределы|уровни)\s+(?:th|тх)\s*(\d{1,2})(?:\s+(\w+))?(?:\s+(\d{1,3}))?",
        query.casefold().strip(),
    )
    if not match:
        return None
    th, kind, page = int(match[1]), match[2], int(match[3] or 1)
    if not 1 <= th <= CATALOG["maxTH"]:
        return "Этой ратуши в установленном снимке нет."
    caps = town_hall_caps(th)
    if not kind:
        kinds = sorted({k for k, _, _ in caps})
        return (
            f"TH{th}. Разделы с известным требованием TH: "
            + ", ".join(kinds)
            + f". Например: /guide лимиты TH{th} heroes 1"
        )
    by_id = {i["id"]: i["ru"] for i in CATALOG["items"]}
    rows = sorted(
        (by_id[id_], level) for k, id_, level in caps if k == kind and id_ in by_id
    )
    start = (page - 1) * 15
    if page < 1 or start >= len(rows):
        return "Такой страницы нет."
    lines = [
        f"TH{th} · {kind}. Верхние уровни по требованию ратуши. Доступность производителя и предмета проверяется отдельно."
    ]
    lines += [f"{name} · ур. {level}" for name, level in rows[start : start + 15]]
    if start + 15 < len(rows):
        lines.append(f"/guide лимиты TH{th} {kind} {page + 1}")
    return "\n".join(lines)
