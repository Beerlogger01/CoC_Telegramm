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
Path("bot/app/data/game.json").write_text(json.dumps(catalog, ensure_ascii=False, indent=1) + "\n")
