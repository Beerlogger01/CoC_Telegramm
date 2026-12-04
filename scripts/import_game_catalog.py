"""Refresh the offline fact index from a reviewed ClashKingAssets revision."""
import json
from pathlib import Path
from urllib.request import urlopen

REVISION = "996a639ec887560bead815f76bc3942d1c931930"

def download(name):
    url = f"https://raw.githubusercontent.com/ClashKingInc/ClashKingAssets/{REVISION}/assets/{name}.json"
    with urlopen(url, timeout=30) as response:
        return json.load(response)

data = download("static_data")
translations = download("translations")
buildings = {r["name"]: r for r in data["buildings"] if r.get("village") == "home"}
rows = []
for kind in ("buildings", "traps", "troops", "spells", "heroes", "pets", "equipment", "guardians"):
    for row in data[kind]:
        if row.get("village", "home") != "home":
            continue
        producer = buildings.get(row.get("production_building"), {})
        requirement = next((level["required_townhall"] for level in producer.get("levels", [])
                            if level["level"] == row.get("production_building_level")), None)
        entry = {"name": row["name"], "ru": translations.get(row["TID"]["name"], {}).get("RU") or row["name"],
                 "kind": kind, "id": row["_id"], "space": row.get("housing_space"), "th": requirement,
                 "building": row.get("production_building"), "buildingLevel": row.get("production_building_level"),
                 "hero": row.get("hero"), "rarity": row.get("rarity"),
                 "levels": len(row.get("levels", [])), "air": row.get("is_air_targeting"),
                 "ground": row.get("is_ground_targeting")}
        levels = row.get("levels") or []
        if levels:
            for field in ("dps", "hitpoints", "duration", "radius"):
                first, last = levels[0].get(field), levels[-1].get(field)
                if type(first) in (float, int) and type(last) in (float, int) and max(first, last) > 0:
                    entry[field] = [first, last]
        rows.append({k: v for k, v in entry.items() if v is not None})
catalog = {"revision": REVISION,
           "maxTH": max(r["level"] for r in buildings["Town Hall"]["levels"]), "items": rows}


# Ship the complete upstream tables separately from the small hot army index.
# The add-on opens this artifact read-only. Rebuilding never touches user databases.
import sqlite3
import tempfile
import zlib
from contextlib import closing

def pack(value):
    return zlib.compress(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())

target = Path("bot/app/data/game.sqlite3")
with tempfile.TemporaryDirectory(dir=target.parent) as stage:
    output = Path(stage) / target.name
    with closing(sqlite3.connect(output)) as db:
        db.executescript("""
            CREATE TABLE object(kind TEXT, ordinal INTEGER, name TEXT, ru TEXT, payload BLOB,
                                PRIMARY KEY(kind,ordinal)) WITHOUT ROWID;
            CREATE INDEX object_name ON object(name);
            CREATE INDEX object_ru ON object(ru);
            CREATE TABLE translation(tid TEXT PRIMARY KEY, payload BLOB) WITHOUT ROWID;
            CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT);
        """)
        db.executemany("INSERT INTO metadata VALUES(?,?)", [("revision", REVISION), ("sections", json.dumps(list(data)))])
        for kind, entries in data.items():
            for idx, row in enumerate(entries):
                tid = (row.get("TID") or {}).get("name") if isinstance(row.get("TID"), dict) else None
                db.execute("INSERT INTO object VALUES(?,?,?,?,?)", (kind, idx, str(row.get("name","")).casefold(),
                           translations.get(tid, {}).get("RU","").casefold(), pack(row)))
        db.executemany("INSERT INTO translation VALUES(?,?)", ((k,pack(v)) for k,v in translations.items()))
        db.commit()
        for kind, entries in data.items():
            stored = db.execute("SELECT payload FROM object WHERE kind=? ORDER BY ordinal", (kind,))
            assert [json.loads(zlib.decompress(value)) for value, in stored] == entries
        assert {k: json.loads(zlib.decompress(v)) for k,v in db.execute("SELECT * FROM translation")} == translations
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    compact = Path(stage) / "game.json"
    compact.write_text(json.dumps(catalog, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    output.replace(target)
    compact.replace(target.with_suffix(".json"))
