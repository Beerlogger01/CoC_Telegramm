"""Bounded comparisons over locally observed history, with independent sample sizes."""

from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import sqlite3

from app.extended_history import defense
from app.war_history import completed_for_clan


def growth(path, tags, days):
    since = (datetime.now(timezone.utc) - timedelta(days=days - 1)).date().isoformat()
    result = []
    with closing(sqlite3.connect(path, timeout=5)) as db:
        for tag in tags:
            rows = db.execute(
                "SELECT day,data FROM player_snapshots WHERE tag=? AND day>=? ORDER BY day LIMIT ?",
                (tag, since, days),
            ).fetchall()
            if len(rows) < 2:
                continue
            first, last = json.loads(rows[0][1]), json.loads(rows[-1][1])
            delta = {
                key: last[key] - first[key]
                for key in ("expLevel", "townHallLevel", "warStars")
                if type(first.get(key)) is int and type(last.get(key)) is int
            }
            if "expLevel" in delta:
                result.append(
                    {
                        "tag": tag,
                        "first": rows[0][0],
                        "last": rows[-1][0],
                        "samples": len(rows),
                        "delta": delta,
                    }
                )
    return sorted(result, key=lambda row: (-row["delta"]["expLevel"], row["tag"]))


def battle_observations(history, clan_tag, mode=None, town_hall=None, losses=False):
    def kind(war):
        if war.get("_warKind") in {"war", "cwl"}:
            return war["_warKind"]
        if war.get("_warTag"):
            return "cwl"
        return "war" if war.get("attacksPerMember") == 2 else "unknown"

    wars = completed_for_clan(history.completed(100), clan_tag)
    if mode:
        wars = [war for war in wars if kind(war) == mode]
    # Restrict the player's own TH at the date of battle, on both offense
    # and defense. Target lookup and opposing attacks still need the enemy side.
    if town_hall is not None:
        wars = [{**war, "clan": {**war["clan"], "members": [
            player for player in war["clan"].get("members") or []
            if player.get("townhallLevel", player.get("townHallLevel")) == town_hall]}}
            for war in wars]
    defenses = defense(wars, clan_tag)
    attacks = defaultdict(list)
    recent = []
    for war in wars:
        own, enemy = war["clan"], war["opponent"]
        targets = {
            p["tag"]: p.get("townhallLevel", p.get("townHallLevel"))
            for p in enemy.get("members", [])
            if p.get("tag")
        }
        used = 0
        for player in own.get("members", []):
            hits = player.get("attacks") or []
            used += len(hits)
            for hit in hits:
                stars, th = hit.get("stars"), player.get("townhallLevel", player.get("townHallLevel"))
                if (
                    th
                    and th == targets.get(hit.get("defenderTag"))
                    and type(stars) is int
                    and 0 <= stars <= 3
                ):
                    attacks[player["tag"]].append(stars)
        if losses:
            scores = [side.get("stars") for side in (own, enemy)]
            if any(type(x) is not int for x in scores) or scores[0] > scores[1]:
                continue
            if scores[0] == scores[1]:
                damage = [side.get("destructionPercentage") for side in (own, enemy)]
                if any(type(x) not in (int, float) for x in damage) or damage[0] >= damage[1]:
                    continue
        if len(recent) < 3:
            side_keys = ("tag", "name", "stars", "destructionPercentage", "attacks")
            recent.append(
                {
                    "ended": war.get("endTime"),
                    "kind": kind(war),
                    "clan": {k: own[k] for k in side_keys if k in own},
                    "opponent": {k: enemy[k] for k in side_keys if k in enemy},
                    "recordedAttacks": used,
                }
            )
    return {
        "completedWars": len(wars),
        "observedTH": town_hall,
        "mode": mode or "all",
        "from": wars[-1].get("endTime") if wars else None,
        "to": wars[0].get("endTime") if wars else None,
        "recent": recent,
        "defense": {
            tag: {k: v for k, v in row.items() if k != "attacks"}
            for tag, row in defenses.items()
        },
        "equalTHAttacks": {
            tag: {
                "samples": len(values),
                "averageStars": round(sum(values) / len(values), 2),
            }
            for tag, values in attacks.items()
        },
    }


def player_attack_log(history, clan_tag, player_tag, mode=None):
    """The twelve latest recorded attacks, newest war and attack order first."""
    wars = completed_for_clan(history.completed(100), clan_tag)
    records = []
    observed_wars = 0
    attack_count = 0
    for war in wars:
        kind = war.get("_warKind") or ("cwl" if war.get("_warTag") else
                                      "war" if war.get("attacksPerMember") == 2 else "unknown")
        if mode and mode != kind:
            continue
        attacker = next((p for p in war["clan"].get("members") or [] if p.get("tag") == player_tag), None)
        if not attacker:
            continue
        observed_wars += 1
        defenders = {p["tag"]: p for p in war["opponent"].get("members") or [] if p.get("tag")}
        attacks = [hit for hit in attacker.get("attacks") or [] if isinstance(hit, dict)]
        attack_count += len(attacks)
        if len(records) >= 12:
            continue
        ordered = sorted(attacks, key=lambda a: a["order"] if type(a.get("order")) is int else 0,
                         reverse=True)
        for hit in ordered[:12 - len(records)]:
            target = defenders.get(hit.get("defenderTag")) or {}
            records.append({
                "kind": kind, "ended": war.get("endTime"), "order": hit.get("order"),
                "seasonId": war.get("_seasonId"), "attackerTH": attacker.get("townhallLevel"),
                "defenderTH": target.get("townhallLevel"), "stars": hit.get("stars"),
                "destruction": hit.get("destructionPercentage"),
            })
    return {"source": "completed clan wars", "tag": player_tag, "mode": mode,
            "warsWithPlayer": observed_wars, "recordedAttacks": attack_count,
            "recentAttacks": records}
