"""Export reviewed, synthetic conversations. Source families belong to exactly one split."""

import argparse
import json
from pathlib import Path
import unicodedata

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "training/dialogues.jsonl"
SPLITS = ("train", "validation", "test")


def load(source=SOURCE):
    splits = {key: [] for key in SPLITS}
    families, seen = {}, set()
    for line in source.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        split, family, turns = row["split"], row["family"], row["messages"]
        if row["source"] != "authored-synthetic" or split not in splits or not family:
            raise ValueError("Unreviewed source, split or family")
        if families.setdefault(family, split) != split:
            raise ValueError("Family split across folds")
        if (
            not turns
            or turns[-1]["role"] != "assistant"
            or not turns[-1]["content"].strip()
        ):
            raise ValueError("Missing completion")
        for message in turns:
            if message["role"] not in {"system", "user", "assistant", "tool"}:
                raise ValueError("Invalid training role")
        question = " ".join(m["content"] for m in turns if m["role"] == "user")
        key = " ".join(unicodedata.normalize("NFKC", question).casefold().split())
        if not key or key in seen:
            raise ValueError("Empty or duplicated training question")
        seen.add(key)
        splits[split].append(row)
    if not all(splits.values()):
        raise ValueError("Empty split")
    return splits


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    target = parser.parse_args().output
    splits = load()
    target.mkdir(parents=True, exist_ok=True)
    for name, rows in splits.items():
        (target / f"{name}.jsonl").write_text(
            "".join(
                json.dumps({"messages": r["messages"]}, ensure_ascii=False) + "\n"
                for r in rows
            ),
            encoding="utf-8",
        )
        print(name, len(rows))
