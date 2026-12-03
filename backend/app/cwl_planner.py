"""Deterministic 15-player CWL planning with bounded, evidence-labelled estimates."""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import combinations

from app.cwl_seasons import deduplicate
from app.account_strength import evaluate
from app.coc_client import current_cwl_players, known_stars, summarize_cwl

SIZE = 15
REWARD_STARS = 8


def town_hall(member):
    value = member.get("townHallLevel") or member.get("townhallLevel")
    return value if type(value) is int and value > 0 else None


def roster(members):
    if not isinstance(members, list):
        return {}
    return {m["tag"]: m for m in members if isinstance(m, dict) and m.get("tag")}


def war_sides(war, clan_tag):
    home, away = war.get("clan") or {}, war.get("opponent") or {}
    return (away, home) if away.get("tag") == clan_tag else (home, away)


def attack_evidence(wars, clan_tag=None):
    """Deduplicate snapshots and use real comparable-TH attacks with a neutral prior later."""
    stats = defaultdict(Counter)
    seen = set()
    for war in wars:
        if war.get("state") != "warEnded":
            continue
        sides = (war.get("clan") or {}, war.get("opponent") or {})
        participants = sorted(str(side.get("tag") or "") for side in sides)
        identity = (war.get("startTime") or war.get("endTime") or war.get("_warTag"), *participants)
        if identity in seen:
            continue
        seen.add(identity)
        for side, other in (sides, sides[::-1]):
            if clan_tag and side.get("tag") != clan_tag:
                continue
            enemies = roster(other.get("members"))
            allowed = war.get("attacksPerMember") or 1
            members = roster(side.get("members"))
            # One defensive outcome per base and war avoids rewarding a succession of
            # failed clean-ups. Use equal-TH opponents only, with the strongest result.
            best_hits = {}
            for enemy in enemies.values():
                attacker_th = town_hall(enemy)
                for hit in enemy.get("attacks") or []:
                    target, stars = hit.get("defenderTag"), hit.get("stars")
                    if (target in members and attacker_th and town_hall(members[target]) == attacker_th
                            and type(stars) is int and 0 <= stars <= 3):
                        best_hits[target] = max(stars, best_hits.get(target, 0))
            for tag, stars in best_hits.items():
                stats[tag]["defenses"] += 1
                stats[tag]["starsConceded"] += stars
            reported = side.get("attacks")
            detailed = sum(len(m.get("attacks") or []) for m in members.values())
            missing_details = type(reported) is int and reported != detailed
            for tag, member in members.items():
                attacks = (member.get("attacks") or [])[:allowed]
                stat = stats[tag]
                # A partially reported side cannot establish who missed a remaining attack.
                if not missing_details or len(attacks) == allowed:
                    stat["possible"] += allowed
                    stat["used"] += len(attacks)
                th = town_hall(member)
                for attack in attacks:
                    defender = enemies.get(attack.get("defenderTag")) or {}
                    if th and town_hall(defender) == th and type(attack.get("stars")) is int and 0 <= attack["stars"] <= 3:
                        stat["comparable"] += 1
                        stat["comparableStars"] += attack["stars"]
    return stats


@dataclass(frozen=True)
class Player:
    tag: str
    name: str
    th: int | None
    defense: float
    power: float
    quality: float
    reliability: float
    coverage: int
    comparable: int
    availability: str = "unknown"
    public_stars: int = 0
    estimated_slot: bool = False
    defense_adjustment: float = 0.0
    comparable_defenses: int = 0

    @property
    def offense(self):
        return self.power + self.quality + 2 * self.reliability

    def display(self):
        return {
            "tag": None if self.estimated_slot else self.tag,
            "name": self.name,
            "townHallLevel": self.th,
            "developmentCoverage": self.coverage,
            "comparableAttacks": self.comparable,
            "comparableDefenses": self.comparable_defenses,
            "availability": self.availability,
        }


def player(member, profiles, history, *, enemy=False, fallback_th=13):
    tag = member["tag"]
    profile = profiles.get(tag) or {}
    th = town_hall(profile) or town_hall(member)
    coverage, development = 0, None
    if profile:
        score = profile.get("measurement") or evaluate({**profile, "townHallLevel": th})
        coverage, development = score["coverage"], score["development"]
    # Shrink development measurements towards the prior by observed category coverage.
    # Buildings are private. Their strength is represented by a TH/development proxy.
    prior = 0.78 if enemy else 0.62
    development = prior + coverage / 100 * ((development or 0) / 100 - prior)
    base = th or fallback_th
    stat = history.get(tag, {})
    possible, used = stat.get("possible", 0), stat.get("used", 0)
    n = stat.get("comparable", 0)
    reliable = (used + (0.97 if enemy else 0.90) * 6) / (possible + 6)
    quality = (stat.get("comparableStars", 0) + 2.15 * 6) / (n + 6) - 2.15
    defenses = stat.get("defenses", 0)
    defense_adjustment = (2.15 * defenses - stat.get("starsConceded", 0)) / (defenses + 6)
    availability = profile.get("warPreference") or "unknown"
    return Player(
        tag, str(profile.get("name") or member.get("name") or tag), th,
        base + 0.45 * development, base + 0.85 * development, quality, reliable,
        coverage, n, availability, profile.get("warStars") or 0,
        defense_adjustment=defense_adjustment, comparable_defenses=defenses,
    )


def strongest(players, preferred=frozenset(), ready=frozenset()):
    return sorted(players, key=lambda p: (-(p.defense + p.defense_adjustment + p.offense), p.tag not in ready,
                                          p.tag not in preferred, -p.public_stars, p.tag))


def pessimistic_lineup(players, fallback_th):
    result = strongest(players)[:SIZE]
    for i in range(len(result), SIZE):
        th = max(fallback_th, max((p.th or 0 for p in result), default=0))
        result.append(Player(f"~{i}", "Неизвестный участник", None, th + 0.4, th + 0.7,
                             0.0, 0.97, 0, 0, estimated_slot=True))
    return strongest(result)


def attack_value(attacker, defender):
    edge = (attacker.power - defender.defense - 0.25) / 1.65
    stars = 2.15 + 0.84 * math.tanh(edge) + attacker.quality - defender.defense_adjustment
    return attacker.reliability * min(2.98, max(0.35, stars))


def side_estimate(attackers, defenders, actual=None, assignments=None):
    """Pair stronger attacks with stronger bases, retaining any observed attack stars."""
    actual = actual or {}
    occupied = {}
    for tag, member in roster(actual.get("members")).items():
        attacks = member.get("attacks") or []
        if attacks:
            attack = attacks[0]
            occupied[tag] = min(3, max(0, attack.get("stars") or 0))
    best = Counter()
    for member in roster(actual.get("members")).values():
        for hit in member.get("attacks") or []:
            target, stars = hit.get("defenderTag"), hit.get("stars")
            if target and type(stars) is int and 0 <= stars <= 3:
                best[target] = max(best[target], stars)
    available = sorted((p for p in defenders if best[p.tag] < 3),
                       key=lambda p: (-(p.defense + p.defense_adjustment), p.tag))
    remaining = sorted((p for p in attackers if p.tag not in occupied), key=lambda p: (-p.offense, p.tag))
    forecast = {}
    gain = 0.0
    for attacker in remaining:
        if not available:
            break
        if actual and best:
            target = max(available, key=lambda d: attack_value(attacker, d) - best[d.tag])
        else:
            target = available[0]
        available.remove(target)
        value = attack_value(attacker, target)
        forecast[attacker.tag] = value
        gain += max(0.0, value - best[target.tag])
        if assignments is not None:
            assignments.append({"attacker": attacker.name, "target": target.name, "targetTag": target.tag,
                                "best": best[target.tag], "gain": round(max(0.0, value-best[target.tag]), 1)})
    # Multiple attacks on one base count only once towards the team's game total.
    observed_stars = actual.get("stars")
    if observed_stars is None:
        observed_stars = sum(best.values())
    return max(observed_stars, min(3 * len(attackers), observed_stars + gain)), forecast


def estimate(team, enemy, own_actual=None, enemy_actual=None):
    own, forecasts = side_estimate(team, enemy, own_actual)
    # A short handed recommendation leaves unmatched attackers with a weak hypothetical target.
    weak_slot = Player("~", "", None, 1, 1, 0, 0, 0, 0, estimated_slot=True)
    enemy_defenses = [*team, *([weak_slot] * max(0, SIZE - len(team)))]
    adverse, _ = side_estimate(enemy, enemy_defenses, enemy_actual)
    return own, adverse, forecasts


def replay(wars, historical=(), clan_tag=None):
    """Walk forward using known battle rosters and earlier completed evidence."""
    earlier = deduplicate([*wars, *historical])
    finished = sorted((w for w in deduplicate(wars) if w.get("state") == "warEnded" and w.get("startTime")
                       and w.get("endTime") and w.get("teamSize") == SIZE), key=lambda w: w["startTime"])
    errors = []
    margins = []
    baseline_errors = []
    baseline_margins = []
    for war in finished:
        sides = [war.get(key) or {} for key in ("clan", "opponent")]
        if not all(len(roster(side.get("members"))) == SIZE and all(town_hall(m) for m in roster(side["members"]).values()) and type(side.get("stars")) is int
                   and 0 <= side["stars"] <= 3 * SIZE for side in sides):
            continue
        prior = attack_evidence([w for w in earlier if w.get("state") == "warEnded"
                                 and w.get("endTime") and w["endTime"] <= war["startTime"]])
        # API side orientation is arbitrary. Apply our/enemy priors by clan identity.
        teams = [[player(m, {}, prior, enemy=side.get("tag") != clan_tag)
                  for m in roster(side["members"]).values()] for side in sides]
        a, b, _ = estimate(*teams)
        errors.extend([abs(a-sides[0]["stars"]), abs(b-sides[1]["stars"])])
        margins.append(abs((a-b) - (sides[0]["stars"]-sides[1]["stars"])))
        baseline_errors.extend(abs(2 * SIZE - side["stars"]) for side in sides)
        baseline_margins.append(abs(sides[0]["stars"]-sides[1]["stars"]))
    def mae(values):
        return round(sum(values) / len(values), 1) if values else None
    return {"wars": len(margins), "skippedWars": len(finished) - len(margins),
            "starsMAE": mae(errors), "marginMAE": mae(margins),
            "baselineStarsMAE": mae(baseline_errors), "baselineMarginMAE": mae(baseline_margins)}


def scouting(tag, wars):
    records = []
    last = None
    for war in sorted(wars, key=lambda w: w.get("startTime") or ""):
        side, other = war_sides(war, tag)
        if side.get("tag") != tag or war.get("state") != "warEnded":
            continue
        members = set(roster(side.get("members")))
        records.append({"round": war.get("_round"), "enemy": other.get("name") or other.get("tag"),
                        "stars": side.get("stars"), "against": other.get("stars"),
                        "destruction": side.get("destructionPercentage"), "used": side.get("attacks"),
                        "changes": len(members-last) if last and len(members)==len(last)==SIZE else None})
        last = members
    return records


def objective(prediction):
    own, enemy, _ = prediction
    # Smooth a 10-star win bonus near a tied forecast to avoid discontinuities.
    return own + 5 * (1 + math.tanh((own - enemy) / 4))


def protected_coverage(team, enemy):
    top_attackers = sorted(team, key=lambda p: (-p.offense, p.tag))[:2]
    top_defenders = sorted(enemy, key=lambda p: (-(p.defense + p.defense_adjustment), p.tag))[:2]
    return tuple(attack_value(a, d) for a, d in zip(top_attackers, top_defenders))


def initial_team(candidates, required, preferred, ready):
    ranked = strongest(candidates, preferred, ready)
    pinned = [p for p in ranked if p.tag in required]
    return (pinned + [p for p in ranked if p.tag not in required])[:SIZE]


def future_stars(candidates, opponent, required, preferred, ready):
    """Estimate attainable stars in a later round with its actual eligibility and matchup."""
    team = initial_team(candidates, required, preferred, ready)
    own, adverse, possible = estimate(team, opponent)
    if len(team) < SIZE or own - adverse < 3:
        return possible
    # Test the weakest unpinned slot. Each alternative estimates one player's opportunity,
    # not a promise that every substitute can occupy the same slot.
    outgoing = next((p for p in reversed(strongest(team)) if p.tag not in required), None)
    if outgoing:
        kept = [p for p in team if p != outgoing]
        baseline = protected_coverage(team, opponent)
        for candidate in candidates:
            if candidate.tag in possible:
                continue
            alternative = [*kept, candidate]
            stars, rival, forecast = estimate(alternative, opponent)
            if (stars >= own - 0.7 and stars - rival >= max(3, own - adverse - 0.9)
                    and all(new >= old - 0.2 for new, old in zip(protected_coverage(alternative, opponent), baseline))):
                possible[candidate.tag] = forecast[candidate.tag]
    return possible


def lineup(candidates, opponent, required, preferred, progress, opportunities, ready=frozenset()):
    """Greedy exchanges under a fixed strongest-lineup quality and win-margin floor."""
    ranked = strongest(candidates, preferred, ready)
    fixed = {p.tag for p in ranked if p.tag in required}
    team = initial_team(ranked, fixed, preferred, ready)
    baseline = estimate(team, opponent)
    bench = sorted(ranked, key=lambda p: p.tag)

    def battle_rank(team, prediction):
        return (round(objective(prediction), 8), sum(p.tag in ready for p in team),
                sum(p.tag in preferred for p in team))

    def improvements(current):
        selected = {p.tag for p in current}
        for i, outgoing in enumerate(current):
            if outgoing.tag not in fixed:
                for incoming in bench:
                    if incoming.tag not in selected:
                        alternative = [*current[:i], incoming, *current[i + 1:]]
                        yield alternative, estimate(alternative, opponent)

    # The strongest individual roster is a starting point. Allow pairing-aware improvements.
    for _ in range(2):
        best = max(improvements(team), key=lambda step: battle_rank(*step), default=None)
        if best is None or battle_rank(*best) <= battle_rank(team, baseline):
            break
        team, baseline = best

    own, adverse, _ = baseline
    baseline_tags = {p.tag for p in team}
    safe_margin = own - adverse
    coverage = protected_coverage(team, opponent)
    if progress is not None and len(team) == SIZE and safe_margin >= 3:
        def rotation_value(prediction):
            _, _, projected = prediction
            total = 0.0
            for tag, stars in projected.items():
                remaining = REWARD_STARS - progress.get(tag, 0.0)
                later = opportunities.get(tag, 0.0)
                if 0 < remaining <= stars + later:
                    total += min(1.0, stars / remaining) + (0.65 if stars >= remaining else 0.0)
                    # Favor candidates whose only viable path includes this opportunity.
                    total += min(stars, max(0.0, remaining - later)) / remaining
                total += 0.24 * (tag in preferred) + 0.12 * (tag in ready)
            return total

        current_value = rotation_value(baseline)
        for _ in range(SIZE):
            best = None
            best_key = (current_value + 1e-8, -math.inf)
            for alternative, prediction in improvements(team):
                stars, rival, _ = prediction
                if stars < own - 0.7 or stars - rival < max(3, safe_margin - 0.9):
                    continue
                rating = rotation_value(prediction)
                candidate_key = (rating, objective(prediction))
                if candidate_key > best_key and all(
                    new >= old - 0.20 for new, old in zip(protected_coverage(alternative, opponent), coverage)
                ):
                    best = alternative
                    best_key = candidate_key
            if best is None:
                break
            team, current_value = best, best_key[0]

    final = estimate(team, opponent)
    reasons = {p.tag: ("required" if p.tag in fixed else "preferred" if p.tag in preferred
                      else "rotation" if p.tag not in baseline_tags else "strength")
               for p in team}
    return strongest(team), final, reasons


def build_plan(group, wars, clan_tag, profiles, historic_wars, public_rosters, readiness, instructions):
    wars = deduplicate(wars)
    clans = {c["tag"]: c for c in group.get("clans") or [] if c.get("tag")}
    state, season = group.get("state"), group.get("seasonId")
    summary = summarize_cwl(group, wars, clan_tag)
    schedule = group.get("rounds") or []
    own_wars = {}
    by_tag = {tag: n for n, r in enumerate(schedule, 1) for tag in r.get("warTags") or [] if tag != "#0"}
    for war in wars:
        our, enemy = war_sides(war, clan_tag)
        number = war.get("_round") or by_tag.get(war.get("_warTag"))
        if our.get("tag") == clan_tag and enemy.get("tag") and type(number) is int and 1 <= number <= 7:
            own_wars[number] = (war, our, enemy)
    count = max(5 if len(clans) == 6 else 7, max(own_wars, default=0))
    sizes = {war.get("teamSize") for war in wars if war.get("teamSize")}
    out = {
        "seasonId": season, "state": state, "teamSize": next(iter(sizes)) if len(sizes) == 1 else None,
        "standings": summary["standings"], "currentPlace": summary["currentPlace"],
        "missingWars": summary["missingWars"], "partial": bool(group.get("partial")) or not summary["standingsComplete"],
        "rounds": [], "rewards": [], "nextRound": None,
    }
    if not season or state == "notInWar":
        return {**out, "status": "unavailable"}
    if sizes - {SIZE}:
        return {**out, "status": "unsupported_size"}

    registered_own = roster(group.get("registeredMembers")) or roster(clans.get(clan_tag, {}).get("members"))
    known_own = {tag: member for _, own, _ in own_wars.values() for tag, member in roster(own.get("members")).items()}
    player_info = registered_own or known_own
    own_stats = attack_evidence([*wars, *historic_wars], clan_tag)
    enemy_stats = attack_evidence(wars)
    players = {tag: player(member, profiles, own_stats) for tag, member in player_info.items()}
    fallback_th = max((p.th or 0 for p in players.values()), default=0) or 13
    observed_rosters = defaultdict(dict)
    for war in wars:
        for side in (war.get("clan") or {}, war.get("opponent") or {}):
            if side.get("tag") != clan_tag:
                observed_rosters[side.get("tag")].update(roster(side.get("members")))
    opponents = {}
    for tag in sorted(clans.keys() | {enemy["tag"] for _, _, enemy in own_wars.values()}):
        if tag == clan_tag:
            continue
        data = clans.get(tag, {})
        registered = roster(data.get("members"))
        public = roster(public_rosters.get(tag))
        observed = {**public, **observed_rosters[tag]}
        source = ("registered" if registered else "public_clan" if public
                  else "observed_roster" if observed else "unavailable")
        ranked = [player(member, profiles, enemy_stats, enemy=True, fallback_th=fallback_th)
                  for member in (registered or observed).values()]
        opponents[tag] = (data.get("name") or tag, source, pessimistic_lineup(ranked, fallback_th), len(registered))
    published = {other["tag"] for _, _, other in own_wars.values()}
    undisclosed = sorted((tag for tag in opponents if tag not in published),
                         key=lambda tag: (-sum(p.offense + p.defense + p.defense_adjustment for p in opponents[tag][2]), tag))
    revealed_closed = max((n for n, (w, _, _) in own_wars.items() if w.get("state") in {"inWar", "warEnded"}),
                          default=0)
    season_closed = state in {"ended", "warEnded"}
    season_stats = current_cwl_players(group, wars, clan_tag)
    earned = Counter({tag: data["stars"] for tag, data in season_stats.items()})
    selected = Counter()
    for war, current, _ in own_wars.values():
        if war.get("state") not in {"warEnded", "inWar"}:
            continue
        for tag, member in roster(current.get("members")).items():
            selected[tag] += 1

    progress = dict(earned)
    published_rounds = set((group.get("_warRounds") or by_tag).values())
    unobserved = published_rounds - own_wars.keys()
    partial_rewards = bool(group.get("partial") or unobserved)
    open_rounds = [n for n in range(1, count + 1) if not season_closed and n >= revealed_closed and n not in unobserved
                   and (n not in own_wars or own_wars[n][0].get("state") == "preparation")]
    games = {tag: [] for tag in players}
    assumptions = iter(undisclosed)
    match_models = {}
    attacks_forecast = league_points = 0.0
    used_slots = 0
    plan_clan = clans.get(clan_tag)

    def available(candidate, number):
        return (candidate.availability != "out"
                and instructions.get(number, {}).get(candidate.tag) != "out"
                and readiness.get(number, {}).get(candidate.tag) not in {"out", "heroes"})

    decisions = {}
    scenarios = {}
    future = Counter()
    potential = {}
    for number in range(1, count + 1):
        _, _, other = own_wars.get(number, ({}, {}, {}))
        tag = other.get("tag")
        if number in open_rounds and not tag:
            tag = next(assumptions, None)
        _, source, opponent, _ = opponents.get(tag) or (
            None, "unavailable", pessimistic_lineup([], fallback_th), 0)
        actual = roster(other.get("members"))
        if len(actual) == SIZE:
            source = "confirmed"
            opponent = strongest(player(member, profiles, enemy_stats, enemy=True, fallback_th=fallback_th)
                                 for member in actual.values())
        scenarios[number] = tag, source, opponent
        if number in open_rounds:
            choices = instructions.get(number, {})
            required = {t for t, action in choices.items() if action == "required"}
            preferred = {t for t, action in choices.items() if action == "preferred"}
            ready = {t for t, response in readiness.get(number, {}).items() if response == "ready"}
            candidates = [p for p in players.values() if available(p, number)]
            decisions[number] = candidates, required, preferred, ready
            potential[number] = future_stars(candidates, opponent, required, preferred, ready)
            future.update(potential[number])

    for number in range(1, count + 1):
        war, current, other = own_wars.get(number, ({}, {}, {}))
        tag, source, opponent = scenarios[number]
        confirmed_schedule = bool(other.get("tag"))
        mutable = number in open_rounds
        phase = war.get("state") or ("forecast" if mutable else "unavailable")
        row = {"number": number, "state": phase, "mutable": mutable, "confirmedSchedule": confirmed_schedule,
               "enemyTag": tag, "enemyName": str(other.get("name") or opponents.get(tag, (None,))[0] or ""),
               "startTime": war.get("startTime"), "endTime": war.get("endTime"),
               "stars": current.get("stars"), "enemyStars": other.get("stars")}
        out["rounds"].append(row)
        if phase == "warEnded":
            row["actual"] = {tag: m.get("name") or tag for tag,m in roster(current.get("members")).items()}
        if phase in {"warEnded", "unavailable"}:
            used_slots += len(roster(current.get("members")))
            continue
        row.update(enemySource=source, enemyLineup=[p.display() for p in opponent],
                   enemyTownHalls=dict(sorted(Counter(p.th for p in opponent if p.th).items(), reverse=True)),
                   enemyUnknown=sum(p.th is None for p in opponent))
        if phase == "inWar":
            team = [players.get(t) or player(m, profiles, own_stats) for t, m in roster(current.get("members")).items()]
            prediction = estimate(team, opponent, current, other)
            reasons = {p.tag: "in_war" for p in team}
        elif mutable:
            if out["nextRound"] is None:
                out["nextRound"] = number
            candidates, required, preferred, ready = decisions[number]
            row["blockedRequired"] = sorted(required - {p.tag for p in candidates})
            future.subtract(potential[number])
            team, prediction, reasons = lineup(candidates, opponent, required, preferred,
                                               None if partial_rewards else progress, future, ready)
            chosen = {p.tag for p in team}
            row["reserve"] = [p.display() for p in strongest(candidates) if p.tag not in chosen]
        else:
            continue

        ours, theirs, forecasts = prediction
        if phase in {"inWar", "preparation"} and source == "confirmed":
            row["targets"] = []
            side_estimate(team, opponent, current, row["targets"])
        if team:
            scored = (current.get("stars") or 0) if phase == "inWar" else 0
            attacks_forecast += ours - scored
            league_points += objective(prediction) - scored
            if tag and len(team) == SIZE:
                match_models[tag] = (ours, theirs)
        used_slots += len(team)
        for participant in team:
            projected = forecasts.get(participant.tag, 0.0)
            progress[participant.tag] = progress.get(participant.tag, 0.0) + projected
            if phase != "inWar" and participant.tag in games:
                games[participant.tag].append(number)
        old_lineup = roster(current.get("members"))
        row.update(lineup=[{**p.display(), "expectedStars": round(forecasts[p.tag], 2) if p.tag in forecasts else None,
                            "reason": reasons[p.tag], "readiness": readiness.get(number, {}).get(p.tag, "unknown")}
                           for p in strongest(team)],
                   suggestedOut=sorted(set(old_lineup) - {p.tag for p in team}) if mutable else [],
                   suggestedIn=sorted({p.tag for p in team} - set(old_lineup)) if mutable and old_lineup else [],
                   rotation=[p.tag for p in team if reasons[p.tag] in {"preferred", "rotation"}],
                   expectedStars=round(ours, 1) if team else None,
                   expectedEnemyStars=round(theirs, 1) if team else None,
                   risk=("incomplete" if len(team) < SIZE or source == "unavailable" else
                         "high" if ours - theirs < 3 else "moderate" if ours - theirs < 7 or source != "confirmed" else "low"))

    for tag, member in sorted({**known_own, **player_info}.items(), key=lambda pair: (-earned[pair[0]], pair[0])):
        forecast = progress.get(tag, 0.0)
        stats = season_stats.get(tag, {})
        out["rewards"].append({"tag": tag, "name": str(member.get("name") or tag), "stars": earned[tag],
                               "partial": partial_rewards,
                               "starsToEight": None if partial_rewards and earned[tag] < REWARD_STARS
                               else max(0, REWARD_STARS - earned[tag]), "playedRounds": stats.get("playedRounds", 0),
                               "assignedRounds": selected[tag], "missedAttacks": stats.get("missedAttacks", 0),
                               "plannedRounds": games.get(tag, []), "expectedSeasonStars": None if partial_rewards else round(forecast, 1),
                               "projectedFullReward": True if earned[tag] >= REWARD_STARS else
                               None if partial_rewards else forecast >= REWARD_STARS})

    predicted_place = None
    if season_closed and not out["partial"] and summary["observedRounds"] == count:
        predicted_place = summary["currentPlace"]
    elif not season_closed and not out["partial"] and plan_clan and len(clans) in {6, 8} and len(match_models) == len(open_rounds) + sum(
        war.get("state") == "inWar" for war, _, _ in own_wars.values()
    ) and (match_models or season_closed) and all(t[1] != "unavailable" for t in opponents.values()):
        predicted_place = project_place(clans, wars, clan_tag, opponents, match_models,
                                        profiles=profiles, evidence=enemy_stats)
    table = out["standings"]
    second_gap = (max(0, table[1]["stars"] + 1 - summary["totalStars"])
                  if not out["partial"] and len(table) >= 2 and summary["currentPlace"] and summary["currentPlace"] > 2 else None)
    return {**out, "pointsToSecond": second_gap, "status": "ok", "roundCount": count, "roundSlots": SIZE, "totalSlots": count * SIZE,
            "usedOrPlannedSlots": used_slots, "registeredCount": len(registered_own),
            "registrationKnown": bool(registered_own), "projectedPlace": predicted_place,
            "projectedRemainingAttackStars": round(attacks_forecast, 1), "projectedRemainingLeaguePoints": round(league_points, 1),
            "validation": replay(wars, historic_wars, clan_tag),
            "registration": [p.display() for p in strongest(players.values())],
            "group": [{"tag": tag, "name": name, "rosterSource": source, "registeredCount": registered, "results": scouting(tag, wars),
                       "threats": [p.display() for p in strongest(observed)[:3]],
                       "strongestAvailableTownHalls": dict(sorted(Counter(p.th for p in observed if p.th).items(), reverse=True)),
                       "unknownTownHalls": sum(p.th is None for p in observed)}
                      for tag, (name, source, observed, registered) in opponents.items()]}


def live_score_complete(side):
    """A live forecast needs the used attacks and the best score per defended base."""
    if known_stars(side) is None:
        return False
    hits = [a for m in roster(side.get("members")).values() for a in m.get("attacks") or []]
    if type(side.get("attacks")) is int and side["attacks"] != len(hits):
        return False
    best = {}
    for attack in hits:
        tag, stars = attack.get("defenderTag"), attack.get("stars")
        if not tag or type(stars) is not int or not 0 <= stars <= 3:
            return False
        best[tag] = max(best.get(tag, 0), stars)
    return sum(best.values()) == side["stars"]


def project_place(clans, wars, clan_tag, opponents, own_models, *, profiles=None, evidence=None):
    """One group scenario; use revealed lineups and remaining attacks for live rivals."""
    profiles, evidence = profiles or {}, evidence or {}
    points = dict.fromkeys(clans, 0.0)
    observed = {}
    for war in wars:
        first, second = war.get("clan") or {}, war.get("opponent") or {}
        if first.get("tag") in clans and second.get("tag") in clans:
            observed[frozenset((first["tag"], second["tag"]))] = (war.get("state"), first, second)
    for first, second in combinations(sorted(clans), 2):
        state, home, away = observed.get(frozenset((first, second)), (None, {}, {}))
        if state == "warEnded":
            if home.get("stars") is None or away.get("stars") is None:
                return None
            stars = home["stars"], away["stars"]
            if stars[0] == stars[1] and any(s.get("destructionPercentage") is None for s in (home, away)):
                return None
            result = [(stars[i], side.get("destructionPercentage") or 0) for i, side in enumerate((home, away))]
            points[home["tag"]] += stars[0] + 10 * (result[0] > result[1])
            points[away["tag"]] += stars[1] + 10 * (result[1] > result[0])
            continue
        if clan_tag in {first, second}:
            rival = second if first == clan_tag else first
            if rival not in own_models:
                return None
            model = own_models[rival]
            stars = model if first == clan_tag else model[::-1]
        else:
            sides = {side.get("tag"): side for side in (home, away)}
            teams = []
            for tag in (first, second):
                actual = sides.get(tag, {})
                members = roster(actual.get("members"))
                if len(members) == SIZE and all(town_hall(m) for m in members.values()):
                    teams.append([player(m, profiles, evidence, enemy=True) for m in members.values()])
                elif state == "inWar":
                    # Never replace an actual partially observed fight with a fresh hypothetical fight.
                    return None
                else:
                    teams.append(opponents[tag][2])
            if state == "inWar":
                if not all(live_score_complete(sides.get(tag, {})) for tag in (first, second)):
                    return None
                stars = estimate(*teams, sides[first], sides[second])[:2]
            else:
                stars = estimate(*teams)[:2]
        points[first] += objective((*stars, {}))
        points[second] += objective((*stars[::-1], {}))
    return 1 + sum(score > points[clan_tag] for score in points.values())
