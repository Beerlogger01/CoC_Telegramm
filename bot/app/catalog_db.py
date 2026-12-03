"""Indexed lookups in the immutable game catalog shipped with the add-on."""
import json
import re
import sqlite3
import zlib
from contextlib import closing
from pathlib import Path

DATABASE = Path(__file__).parent / "data/game.sqlite3"


def lookup(query):
    query = re.sub(r"^(?:справка|что такое|что за)\s+", "", query.casefold().strip().rstrip("?!"))
    level = re.search(r"\s+(?:уровень|ур\.?)\s*(\d{1,3})$", query)
    name = query[:level.start()] if level else query
    with closing(sqlite3.connect(DATABASE.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        if query == "разделы":
            return "Разделы справочника\n" + "\n".join(
                f"{kind} · {count}" for kind, count in db.execute("SELECT kind,count(*) FROM object GROUP BY kind")
            ) + "\nОткрыть список: /guide раздел troops 1"
        raw = re.fullmatch(r"поля ([a-z_]+)/#(\d{1,5})(?: (\d{1,5}))?", query)
        if raw:
            kind, number, page = raw[1], int(raw[2]), max(1, int(raw[3] or 1))
            row = db.execute("SELECT payload FROM object WHERE kind=? AND ordinal=?", (kind,number-1)).fetchone()
            if not row:
                return "Запись отсутствует в источнике."
            lines = json.dumps(json.loads(zlib.decompress(row[0])), ensure_ascii=False, indent=1)
            offset = (page-1)*1500
            if offset >= len(lines):
                return "Страница отсутствует."
            return lines[offset:offset+1500] + (
                f"\nДальше: /guide поля {kind}/#{number} {page+1}" if offset+1500<len(lines) else "")
        if query.startswith("перевод "):
            tid = query.split(maxsplit=1)[1].upper()
            row = db.execute("SELECT payload FROM translation WHERE tid=?", (tid,)).fetchone()
            if not row:
                return "Такой ключ перевода отсутствует."
            languages = json.loads(zlib.decompress(row[0]))
            return "\n".join(f"{key}: {languages[key]}" for key in ("RU","EN") if key in languages)
        section = re.fullmatch(r"раздел ([a-z_]+)(?: (\d{1,4}))?", query)
        if section:
            kind, page = section[1], max(1, int(section[2] or 1))
            rows = db.execute("SELECT ru,name,ordinal FROM object WHERE kind=? ORDER BY ordinal LIMIT 16 OFFSET ?",
                              (kind, (page-1)*15)).fetchall()
            if not rows:
                return "В этом разделе на указанной странице нет записей."
            labels = [f"#{idx+1} · {ru or en or kind}" for ru, en, idx in rows[:15]]
            return f"{kind} · стр. {page}\n" + "\n".join(labels) + (
                f"\nДальше: /guide раздел {kind} {page+1}" if len(rows)>15 else "")
        kind, sep, term = name.partition("/")
        rows = db.execute("SELECT kind,payload FROM object WHERE (name=? OR ru=?) AND (?='' OR kind=?) ORDER BY kind,ordinal LIMIT 10",
                          (term if sep else name, term if sep else name, kind if sep else "", kind)).fetchall()
        if sep and re.fullmatch(r"#\d{1,5}", term):
            rows = db.execute("SELECT kind,payload FROM object WHERE kind=? AND ordinal=?",
                              (kind, int(term[1:])-1)).fetchall()
        if not rows:
            return None
        cards = []
        for kind, blob in rows:
            obj = json.loads(zlib.decompress(blob))
            title = obj.get("name") or name
            if kind == "equipment":
                from app.game_knowledge import equipment_name
                title = equipment_name(title)
            label = f"{title} · {kind}" + (f" · {obj['village']}" if obj.get("village") else "")
            if level:
                fields = next((v for v in obj.get("levels", []) if v.get("level")==int(level[1])), None)
                if fields is None:
                    cards.append(label + " · уровень отсутствует в источнике")
                    continue
                label += f" · ур. {int(level[1])}"
            else:
                fields = obj
            detail = [f"{k}: {v}" for k,v in fields.items() if isinstance(v,(str,float,int)) and
                      k not in {"name","_id","village","level","thumbnail","info"} and len(str(v))<=160]
            for key, value in fields.items():
                if key not in {"TID", "levels"} and isinstance(value, (dict, list)):
                    compact = json.dumps(value, ensure_ascii=False)
                    if len(compact) <= 220:
                        detail.append(f"{key}: {compact}")
            cards.append(label + "\n" + "\n".join(detail[:18]))
        return "\n\n".join(cards)[:3800]
