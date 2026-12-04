"""Build the small secondary index from a pinned, reviewed Clash Armies JSON5 download."""

import argparse
import hashlib
import json
from pathlib import Path

REVISION = "88aefe3fdc5de2a52014dde75550a63ca810c1ab"
SHA256 = "4dee707cb733dadcb91b7d7ee9b188b9d98a95588cc1f8044bf2b96d069a8aa1"
ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    args = parser.parse_args()
    raw = args.input.read_bytes()
    if hashlib.sha256(raw).hexdigest() != SHA256:
        parser.error("Source hash differs from the reviewed snapshot")
    import json5

    source = json5.loads(raw.decode("utf-8"))
    fields = (
        "troopCapacity",
        "spellCapacity",
        "siegeCapacity",
        "ccTroopCapacity",
        "ccSpellCapacity",
        "ccSiegeCapacity",
        "heroSlots",
    )
    halls = {
        str(r["level"]): {key: r[key] for key in fields} for r in source["townHalls"]
    }
    squads = {
        str(x["clashId"]): x["housingSpace"]
        for x in source["troops"]
        if x.get("squadMembers")
    }
    payload = {"revision": REVISION, "townHalls": halls, "squadHousing": squads}
    path = ROOT / "bot/app/data/army-limits.json"
    path.with_suffix(".tmp").write_text(
        json.dumps(payload, indent=2) + "\n", encoding="utf-8"
    )
    path.with_suffix(".tmp").replace(path)


if __name__ == "__main__":
    main()
