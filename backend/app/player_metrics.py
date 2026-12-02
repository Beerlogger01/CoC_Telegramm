"""Assemble comparable daily metrics using the same evidence as the live ratings."""
from __future__ import annotations

import hashlib
import json

from app.account_strength import measure_with_basis
from app.coc_client import lineup_player
from app.extended_history import defense
from app.selection import RATING_FORMULA_VERSION, SelectionStore, score_and_categorize
from app.war_history import summarize_wars


def build_metric_snapshots(clan_tag: str, roster: list[dict], profiles: list[dict],
                           wars_by_mode: dict[str, list[dict]], policy: SelectionStore) -> dict[str, dict]:
    records = {mode: summarize_wars(wars, clan_tag) for mode, wars in wars_by_mode.items()}
    defenses = {mode: defense(wars, clan_tag) for mode, wars in wars_by_mode.items()}
    ranking = [lineup_player(member, profile, records["war"].get(member["tag"]), records["cwl"].get(member["tag"]))
               for member, profile in zip(roster, profiles, strict=True)]
    computed = {}
    prefs = policy.get_preferences(clan_tag)
    complete_roster = all(profiles)
    for mode in ("war", "cwl"):
        weights = policy.weights(mode)
        computed[mode] = {row["tag"]: row for row in score_and_categorize(
            ranking, weights, prefs, mode=mode)["clanRanking"]}
    snapshots = {}
    for member, profile in zip(roster, profiles, strict=True):
        tag = member["tag"]
        if not profile:
            continue
        account, signature = measure_with_basis(profile)
        snapshots[tag] = {
            "formulaVersion": RATING_FORMULA_VERSION, "clanTag": clan_tag,
            "accountStrength": account["accountStrength"],
            "accountStrengthVersion": account["formulaVersion"],
            "accountStrengthCoverage": account["coverage"],
            # Same coverage alone permits different units or game-level caps.
            "accountStrengthBasis": hashlib.sha256(json.dumps(signature).encode()).hexdigest()
            if signature is not None else None,
            "activity": {"donations": member.get("donations"), "leagueTier": (profile.get("leagueTier") or {}).get("name"),
                         "attackWins": profile.get("attackWins"), "warStars": profile.get("warStars")},
        }
        for mode in ("war", "cwl"):
            result = computed[mode][tag]
            record, defended = records[mode].get(tag, {}), defenses[mode].get(tag, {})
            snapshots[tag][mode] = {
                "discipline": record.get("reliabilityPct"), "attackQuality": record.get("qualityPct"),
                "defense": defended.get("defenseIndex"), "confidence": result["confidence"],
                "ratingScore": result["selectionScore"] if complete_roster else None,
                "rank": result["clanRank"] if complete_roster else None,
                "clanSize": len(roster), "weights": result["scoreWeights"],
                "components": dict(result["scoreComponents"]),
                "sample": {"wars": record.get("wars", 0), "attacks": record.get("attacksUsed", 0),
                           "assignments": record.get("attacksPossible", 0),
                           "knownTargets": record.get("knownTargetAttacks", 0),
                           "defenses": defended.get("attacksReceived", 0),
                           "equalTHDefenses": defended.get("equalTHAttacks", 0)},
            }
    return snapshots
