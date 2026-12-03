from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

import httpx
from app.cache import TTLCache

from app.cache import get_cached_json, set_cached_json
from app.cwl_seasons import GROUP_STATES, belongs_to, deduplicate, group_identity, group_matches_clan, round_tags, war_key
from app.settings import settings
from app.war_history import WarHistory, summarize_wars
from app.selection import SelectionStore, cwl_bonus_candidates, score_and_categorize
from app.war_metrics import missed_war_streak

logger = logging.getLogger(__name__)

TAG_PATTERN = re.compile(r"^[0289PYLQGRJCUV]+$")


class InvalidTagError(ValueError):
    pass


class NotFoundError(ValueError):
    pass


class UnauthorizedError(ValueError):
    pass


class ForbiddenError(ValueError):
    pass


class RateLimitError(ValueError):
    pass


def normalize_tag(tag: str) -> str:
    cleaned = tag.replace(" ", "").strip().upper()
    if not cleaned.startswith("#"):
        cleaned = f"#{cleaned}"
    raw = cleaned.lstrip("#")
    if not raw or not TAG_PATTERN.fullmatch(raw):
        logger.warning("Invalid tag format input=%s normalized=%s", tag, cleaned)
        raise InvalidTagError("Invalid tag format")
    logger.info("Normalized tag input=%s normalized=%s", tag, cleaned)
    return cleaned


def encode_tag(tag: str) -> str:
    return normalize_tag(tag).replace("#", "%23")


def _cache_ttl(key: str, payload: dict) -> int:
    if key.startswith("cwl:"):
        return min(settings.cache_ttl_seconds, 20)
    if key.startswith("cwl-war:") and payload.get("state") != "warEnded":
        return min(settings.cache_ttl_seconds, 60)
    return settings.cache_ttl_seconds


async def fetch_with_cache(client, redis, cache_key, url, *, recover_key=True):
    async def load():
        async with redis.outbound:
            return await _fetch_with_cache(client, redis, cache_key, url, recover_key=recover_key)
    return await redis.singleflight(cache_key, load)


async def _fetch_with_cache(
    client: httpx.AsyncClient,
    redis: TTLCache,
    cache_key: str,
    url: str,
    *, recover_key: bool = True,
) -> dict[str, Any]:
    cached = await get_cached_json(redis, cache_key)
    if cached:
        logger.info("Cache hit key=%s", cache_key)
        return cached

    credential = client.headers.get("Authorization") if hasattr(client, "headers") else None
    try:
        logger.info("CoC API request url=%s", url)
        response = await client.get(url)
    except httpx.TimeoutException as exc:
        logger.warning("CoC API timeout", exc_info=exc)
        raise TimeoutError("CoC API timeout") from exc
    except httpx.RequestError as exc:
        logger.warning("CoC API request failed", exc_info=exc)
        raise RuntimeError("CoC API unavailable") from exc

    logger.info("CoC API response status=%s url=%s", response.status_code, url)
    if response.status_code == 401:
        raise UnauthorizedError("Unauthorized token")
    if response.status_code == 403:
        manager = getattr(client, "key_manager", None)
        changed = bool(manager and client.headers.get("Authorization") != credential)
        if recover_key and manager and (changed or await manager.recover() or client.headers.get("Authorization") != credential):
            response = await client.get(url)
            if response.status_code == 200:
                payload = response.json()
                await set_cached_json(redis, cache_key, payload, _cache_ttl(cache_key, payload))
                return payload
        raise ForbiddenError("Forbidden (IP not whitelisted or token invalid)")
    if response.status_code == 429:
        raise RateLimitError("Rate limit exceeded")
    if response.status_code == 404:
        raise NotFoundError("Not found")
    if response.status_code >= 400:
        raise RuntimeError("CoC API error")

    payload = response.json()
    await set_cached_json(redis, cache_key, payload, _cache_ttl(cache_key, payload))
    return payload


async def get_clan(client: httpx.AsyncClient, redis: TTLCache) -> dict[str, Any]:
    clan_tag = normalize_tag(settings.coc_clan_tag)
    cache_key = f"clan:{clan_tag}"
    url = f"{settings.coc_api_base}/clans/{encode_tag(clan_tag)}"
    return await fetch_with_cache(client, redis, cache_key, url)


async def get_player(client: httpx.AsyncClient, redis: TTLCache, tag: str) -> dict[str, Any]:
    normalized = normalize_tag(tag)
    cache_key = f"player:{normalized}"
    url = f"{settings.coc_api_base}/players/{encode_tag(normalized)}"
    return await fetch_with_cache(client, redis, cache_key, url)


async def get_regular_war(client: httpx.AsyncClient, redis: TTLCache) -> dict[str, Any]:
    clan_tag = normalize_tag(settings.coc_clan_tag)
    url = f"{settings.coc_api_base}/clans/{encode_tag(clan_tag)}/currentwar"
    return await fetch_with_cache(client, redis, f"war:{clan_tag}", url)


async def get_league_wars(
    client: httpx.AsyncClient, redis: TTLCache, *, include_all: bool = False
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Fetch current CWL group and this clan's round wars (bounded concurrency)."""
    clan_tag = normalize_tag(settings.coc_clan_tag)
    url = f"{settings.coc_api_base}/clans/{encode_tag(clan_tag)}/currentwar/leaguegroup"
    try:
        group = await fetch_with_cache(client, redis, f"cwl:{clan_tag}", url)
    except NotFoundError:
        return {"state": "notInWar"}, []
    if not group_matches_clan(group, clan_tag):
        return {"state": "unavailable"}, []
    round_numbers = round_tags(group)
    season_id, _, _ = group_identity(group, round_numbers)
    # CWL normally has at most 28 wars in an eight-clan group.
    semaphore = asyncio.Semaphore(4)

    async def fetch_one(tag: str) -> dict[str, Any] | None:
        async with semaphore:
            try:
                data = await fetch_with_cache(
                    client, redis, f"cwl-war:{tag}",
                    f"{settings.coc_api_base}/clanwarleagues/wars/{encode_tag(tag)}",
                )
                if war_key(data) and (include_all or belongs_to(data, clan_tag)):
                    return {**data, "_warTag": tag, "_round": round_numbers[tag],
                            "_seasonId": season_id, "_warKind": "cwl"}
            except (InvalidTagError, NotFoundError, RateLimitError, ForbiddenError, UnauthorizedError, RuntimeError, TimeoutError):
                return None
        return None

    fetched = await asyncio.gather(*(fetch_one(tag) for tag in list(round_numbers)[:40]))
    return group, [war for war in fetched if war is not None]


async def get_current_cwl(client, cache, history: WarHistory | None = None, *, include_all=False):
    """Return a live group and only that group's proven war snapshots."""
    clan_tag = normalize_tag(settings.coc_clan_tag)
    try:
        group, wars = await get_league_wars(client, cache, include_all=True)
    except (ForbiddenError, UnauthorizedError, RateLimitError, RuntimeError, TimeoutError):
        return {"state": "unavailable", "seasonId": None, "partial": True, "registeredMembers": []}, []
    state = group.get("state") if group_matches_clan(group, clan_tag) else "unavailable"
    if state not in GROUP_STATES:
        state = "notInWar" if state == "notInWar" else "unavailable"
        if state == "notInWar" and history:
            await asyncio.to_thread(history.cwl.clear_active, clan_tag)
        return {"state": state, "seasonId": None, "partial": state == "unavailable",
                "registeredMembers": []}, []
    tags = round_tags(group)
    season_id, api_season, group_id = group_identity(group, tags)
    if history:
        # A concurrent reader can safely get or update the same snapshots.
        fresh = {war.get("_warTag"): war for war in wars}
        season_id, saved, saved_tags = await asyncio.to_thread(history.cwl.sync, clan_tag, group, wars)
        tags = saved_tags or tags
        wars = []
        for saved_war in saved:
            tag = saved_war["_warTag"]
            visible = fresh.get(tag, {}).get("state") == saved_war["state"]
            if visible or saved_war["state"] == "warEnded":
                # Use the snapshot accepted by the archive, not a possibly truncated
                # or older raw response that the archive has rejected.
                wars.append(saved_war)
    if not season_id:
        wars = []
    own = [war for war in wars if belongs_to(war, clan_tag)]
    recorded_tags = {war.get("_warTag") for war in wars}
    own_rounds = {war.get("_round") for war in own}
    missing_tags = {tag for tag in tags if tag not in recorded_tags}
    published_rounds = len(set(tags.values()))
    partial = (not season_id or group.get("rounds") is None
               or any(tags[tag] not in own_rounds for tag in missing_tags)
               or (state != "preparation" and not published_rounds))
    for war in own:
        side = orient_war_for_clan(war, clan_tag).get("clan") or {}
        members = side.get("members")
        if war.get("state") == "warEnded" and (not members or len(members) < (war.get("teamSize") or 1)):
            partial = True
    ours = next((clan for clan in group.get("clans") or [] if clan.get("tag") == clan_tag), {})
    return {**group, "state": state, "seasonId": season_id, "apiSeason": api_season, "_warRounds": tags,
            "groupId": group_id, "partial": partial,
            "registeredMembers": ours.get("members") or [],
            "missingWars": len(missing_tags)}, wars if include_all else own


def current_cwl_players(group: dict, wars: list[dict], clan_tag: str) -> dict[str, dict]:
    """Live stars, plus assignment and discipline from completed rounds only."""
    if not group.get("seasonId"):
        return {}
    own = deduplicate(war for war in wars if belongs_to(war, clan_tag))
    completed = summarize_wars(own, clan_tag)
    players = {}
    for member in group.get("registeredMembers") or []:
        if member.get("tag"):
            players[member["tag"]] = {"name": member.get("name")}
    for war in own:
        if war.get("state") not in {"inWar", "warEnded"}:
            continue
        side = orient_war_for_clan(war, clan_tag).get("clan") or {}
        seen_members = set()
        for member in side.get("members") or []:
            tag = member.get("tag")
            if not tag or tag in seen_members:
                continue
            seen_members.add(tag)
            row = players.setdefault(tag, {"name": member.get("name")})
            attacks = (member.get("attacks") or [])[:1]
            row["playedRounds"] = row.get("playedRounds", 0) + bool(attacks)
            row["stars"] = row.get("stars", 0) + sum(min(3, max(0, int(a.get("stars") or 0)))
                                                    for a in attacks)
    for tag, row in players.items():
        record = completed.get(tag, {})
        row.update(
            seasonId=group["seasonId"], stars=row.get("stars", 0),
            playedRounds=row.get("playedRounds", 0), starsToEight=max(0, 8 - row.get("stars", 0)),
            wars=record.get("wars", 0), missedAttacks=record.get("missedAttacks", 0),
            completedStars=record.get("stars", 0), qualityPct=record.get("qualityPct"),
            partial=bool(group.get("partial")),
        )
    return players


def historical_cwl_wars(history: WarHistory | None, clan_tag: str, group: dict) -> list[dict]:
    if history is None:
        return []
    current = group.get("seasonId")
    if group.get("state") != "notInWar" and not current:
        current = history.cwl.last_confirmed_current(clan_tag)
    return [war for war in history.cwl_archived(clan_tag)
            if not current or war.get("_seasonId") != current]


def known_stars(side: dict) -> int | None:
    value = side.get("stars")
    return value if type(value) is int and value >= 0 else None


def cwl_result(state: str | None, own: dict, enemy: dict) -> str:
    if state != "warEnded":
        return "pending"
    s, e = known_stars(own), known_stars(enemy)
    if s is None or e is None:
        return "unknown"
    if s != e:
        return "win" if s > e else "loss"
    damage, enemy_damage = own.get("destructionPercentage"), enemy.get("destructionPercentage")
    if damage is None or enemy_damage is None:
        return "unknown"
    return "win" if damage > enemy_damage else "loss" if damage < enemy_damage else "draw"


def summarize_cwl(group: dict[str, Any], wars: list[dict[str, Any]], clan_tag: str) -> dict[str, Any]:
    """Own results and group ranking: attack stars + 10 per completed win, then destruction."""
    observed = []
    round_numbers = group.get("_warRounds") or round_tags(group)
    wars = deduplicate(wars)
    for war in sorted(wars, key=lambda x: x.get("startTime") or ""):
        own, enemy = war.get("clan") or {}, war.get("opponent") or {}
        if enemy.get("tag") == clan_tag:
            own, enemy = enemy, own
        if own.get("tag") != clan_tag:
            continue
        s, e = known_stars(own), known_stars(enemy)
        result = cwl_result(war.get("state"), own, enemy)
        observed.append({
            "roundNumber": war.get("_round") or round_numbers.get(war.get("_warTag")) or len(observed) + 1,
            "enemy": enemy.get("name") or "Соперник", "result": result,
            "stars": s, "enemyStars": e, "startTime": war.get("startTime"), "warTag": war.get("_warTag"),
        })
    def empty_row(tag: str, name: str | None) -> dict:
        return {"tag": tag, "name": name or tag, "stars": 0, "attackStars": 0,
                "wins": 0, "wars": 0, "destruction": 0., "destructionKnown": True,
                "scoreComplete": True}

    standings = {c["tag"]: empty_row(c["tag"], c.get("name"))
                 for c in group.get("clans") or [] if c.get("tag")}
    unique = set()
    fetched_tags = set()
    for war in wars:
        sides = [war.get("clan") or {}, war.get("opponent") or {}]
        if not all(s.get("tag") for s in sides):
            continue
        identity = war.get("_warTag") or (war.get("startTime"), tuple(sorted(s["tag"] for s in sides)))
        if identity in unique:
            continue
        unique.add(identity)
        if war.get("_warTag"):
            fetched_tags.add(war["_warTag"])
        if war.get("state") not in {"inWar", "warEnded"}:
            continue
        for i, side in enumerate(sides):
            row = standings.setdefault(side["tag"], empty_row(side["tag"], side.get("name")))
            opponent = sides[1 - i]
            stars = known_stars(side)
            damage = side.get("destructionPercentage")
            result = cwl_result(war.get("state"), side, opponent)
            won = result == "win"
            row["scoreComplete"] &= stars is not None and result != "unknown"
            # Totals are confirmed lower bounds until missing observations arrive.
            row["attackStars"] += stars if stars is not None else 0
            row["wins"] += int(won)
            row["stars"] += (stars if stars is not None else 0) + (10 if won else 0)
            row["wars"] += 1
            row["destruction"] = round(row["destruction"] + float(damage or 0), 5)
            row["destructionKnown"] &= damage is not None
    table = sorted(standings.values(), key=lambda row: (-row["stars"], -row["destruction"], row["tag"]))
    scores_complete = all(row["scoreComplete"] for row in table)
    for row in table:
        # Missing scores/bonuses can change the order; don't present a rank as known.
        row["place"] = (1 + sum((other["stars"], other["destruction"]) > (row["stars"], row["destruction"])
                                for other in table)) if scores_complete else None
    missing = len(round_numbers.keys() - fetched_tags)
    own_row = next((row for row in table if row["tag"] == clan_tag), None)
    return {
        "standings": table, "currentPlace": own_row["place"] if own_row else None,
        "totalStars": own_row["stars"] if own_row else sum(r["stars"] or 0 for r in observed),
        "attackStars": own_row["attackStars"] if own_row else sum(r["stars"] or 0 for r in observed),
        "scoresComplete": scores_complete,
        "ownScoreComplete": own_row["scoreComplete"] if own_row else not observed,
        "winBonus": 10 * own_row["wins"] if own_row else 0,
        "standingsComplete": bool(table) and missing == 0 and scores_complete and all(row["destructionKnown"] for row in table),
        "missingWars": missing,
        "state": group.get("state") or "notInWar",
        "scheduledRounds": (len(group.get("rounds") or []) or 7) if group.get("state") in GROUP_STATES else 0,
        "observedRounds": len(observed),
        "wins": sum(x["result"] == "win" for x in observed),
        "draws": sum(x["result"] == "draw" for x in observed),
        "losses": sum(x["result"] == "loss" for x in observed),
        "rounds": observed,
    }


async def get_cwl_summary(client: httpx.AsyncClient, redis: TTLCache,
                          history: WarHistory | None = None, *, current_only: bool = False) -> dict[str, Any]:
    group, wars = await get_current_cwl(client, redis, history, include_all=True)
    clan_tag = normalize_tag(settings.coc_clan_tag)
    standings = summarize_cwl(group, wars, clan_tag)
    summary = {**standings, "seasonId": group.get("seasonId"),
               "season": group.get("apiSeason"), "partial": group["partial"],
               "standingsPartial": group["partial"] or not standings["standingsComplete"],
               "playerProgress": current_cwl_players(group, wars, clan_tag)}
    from app.round_facts import inspect_side
    own = [orient_war_for_clan(w, clan_tag) for w in wars if belongs_to(w, clan_tag)]
    active = [w for w in own if w.get("state") == "inWar"]
    if len(active) == 1:
        war = active[0]
        size = war.get("teamSize")
        if type(size) is int and 0 < size <= 50 and war.get("attacksPerMember", 1) == 1:
            home, enemy = war["clan"], war["opponent"]
            summary["liveRound"] = {"number": war.get("_round"), "own": inspect_side(home, enemy, size),
                                    "enemy": inspect_side(enemy, home, size)}
    summary["roundStates"] = {state: sum(w.get("state") == state for w in own)
                              for state in ("warEnded", "inWar", "preparation")}
    if current_only:
        return summary
    archived = await asyncio.to_thread(historical_cwl_wars, history, clan_tag, group)
    labels = await asyncio.to_thread(history.cwl.season_labels, clan_tag) if history else {}
    seasons = {}
    for war in archived:
        identity = war.get("_seasonId")
        row = seasons.setdefault(identity, {"seasonId": identity, "season": labels.get(identity),
                                             "rounds": 0, "stars": 0, "latestWar": ""})
        row["rounds"] += 1
        stars = known_stars(orient_war_for_clan(war, clan_tag).get("clan") or {})
        row["stars"] += stars if stars is not None else 0
        row["partial"] = row.get("partial", False) or stars is None
        row["latestWar"] = max(row["latestWar"], war.get("startTime") or "")
    return {**summary, "pastSeasons": sorted(seasons.values(), key=lambda row: row["latestWar"], reverse=True)}


def orient_war_for_clan(war: dict[str, Any], clan_tag: str) -> dict[str, Any]:
    """Keep our side under 'clan', even when CWL represents us as opponent."""
    home = war.get("clan") or {}
    away = war.get("opponent") or {}
    if home.get("tag") != clan_tag and away.get("tag") == clan_tag:
        return {**war, "clan": away, "opponent": home}
    return war


async def get_war(client: httpx.AsyncClient, redis: TTLCache) -> dict[str, Any]:
    """Regular current war, or the current CWL war when the regular endpoint is empty."""
    regular = await get_regular_war(client, redis)
    if regular.get("state") in {"preparation", "inWar"}:
        return regular
    try:
        _, wars = await get_league_wars(client, redis)
    except ForbiddenError:
        return regular
    live = [war for war in wars if war.get("state") in {"preparation", "inWar"}]
    if not live:
        return regular
    selected = max(
        live,
        key=lambda war: (war.get("state") == "inWar", war.get("startTime") or ""),
    )
    return orient_war_for_clan(selected, normalize_tag(settings.coc_clan_tag))


async def get_clan_members(client: httpx.AsyncClient, redis: TTLCache, limit: int = 50) -> dict[str, Any]:
    """Get clan members, sorted by trophies."""
    clan_data = await get_clan(client, redis)
    members = clan_data.get("memberList", [])
    # Sort by trophies descending
    sorted_members = sorted(members, key=lambda m: m.get("trophies", 0), reverse=True)
    return {
        "clanName": clan_data.get("name"),
        "clanTag": clan_data.get("tag"),
        "members": sorted_members[:limit]
    }


async def get_clan_activity_report(client: httpx.AsyncClient, redis: TTLCache) -> dict[str, Any]:
    """Get comprehensive clan activity report."""
    # Get clan data
    clan_data = await get_clan(client, redis)
    members = clan_data.get("memberList", [])
    
    # Get war data
    war_data = await get_war(client, redis)
    war_state = war_data.get("state", "notInWar")
    
    # Calculate stats
    total_members = len(members)
    total_trophies = sum(m.get("trophies", 0) for m in members)
    avg_trophies = total_trophies // total_members if total_members > 0 else 0
    
    # Get war stars if in war
    war_stars = 0
    if war_state == "inWar":
        war_members = war_data.get("clan", {}).get("members", [])
        war_stars = sum(m.get("stars", 0) for m in war_members)
    
    # The public API has no lastSeen field; only rank measured donations.
    members_by_activity = sorted(
        members,
        key=lambda m: int(m.get("donations", 0)),
        reverse=True,
    )
    
    # Most and least active
    most_active = members_by_activity[:5] if members_by_activity else []
    least_active = members_by_activity[-5:] if len(members_by_activity) > 5 else []
    
    # War attacks info
    war_attacks_done = 0
    war_attacks_remaining = 0
    if war_state == "inWar":
        war_members = war_data.get("clan", {}).get("members", [])
        per_member = int(war_data.get("attacksPerMember") or 1)
        war_attacks_done = sum(len(m.get("attacks") or []) for m in war_members)
        war_attacks_remaining = sum(max(0, per_member - len(m.get("attacks") or [])) for m in war_members)
    
    return {
        "clanName": clan_data.get("name"),
        "clanTag": clan_data.get("tag"),
        "clanLevel": clan_data.get("clanLevel"),
        "members": {
            "total": total_members,
            "totalTrophies": total_trophies,
            "avgTrophies": avg_trophies,
        },
        "war": {
            "state": war_state,
            "stars": war_stars,
            "attacksDone": war_attacks_done,
            "attacksRemaining": war_attacks_remaining,
            "enemyName": war_data.get("opponent", {}).get("name") if war_state == "inWar" else None,
        },
        "activity": {
            "mostActive": [
                {
                    "name": m.get("name"),
                    "tag": m.get("tag"),
                    "role": m.get("role"),
                    "donations": m.get("donations", 0),
                    "trophies": m.get("trophies"),
                }
                for m in most_active
            ],
            "leastActive": [
                {
                    "name": m.get("name"),
                    "tag": m.get("tag"),
                    "role": m.get("role"),
                    "donations": m.get("donations", 0),
                    "trophies": m.get("trophies"),
                }
                for m in least_active
            ],
        }
    }

async def get_clan_raids(client: httpx.AsyncClient, redis: TTLCache) -> dict[str, Any]:
    """Return the latest real raid season, including completed results."""
    clan_tag = normalize_tag(settings.coc_clan_tag)
    data = await fetch_with_cache(
        client, redis, f"raids:{clan_tag}",
        f"{settings.coc_api_base}/clans/{encode_tag(clan_tag)}/capitalraidseasons",
    )
    items = data.get("items") or []
    if not items:
        return {"currentRaid": None}
    latest = items[0]
    fields = ("state", "startTime", "endTime", "capitalTotalLoot", "raidsCompleted",
              "totalAttacks", "offensiveReward", "defensiveReward", "members")
    return {"currentRaid": {key: latest[key] for key in fields if key in latest}}


async def get_clan_games(client: httpx.AsyncClient, redis: TTLCache) -> dict[str, Any]:
    """Report that Clan Games progress is not exposed by the public API."""
    clan_tag = normalize_tag(settings.coc_clan_tag)
    cache_key = f"games:{clan_tag}"
    url = f"{settings.coc_api_base}/clans/{encode_tag(clan_tag)}"
    
    data = await fetch_with_cache(client, redis, cache_key, url)
    if not data.get("clanGames"):
        return {
            "currentGames": None,
            "unsupported": True,
            "message": "Clan Games progress is not available in the public API.",
        }
    return {"currentGames": data["clanGames"], "unsupported": False}


async def get_player_activity(client: httpx.AsyncClient, redis: TTLCache) -> dict[str, Any]:
    """Get clan members activity statistics."""
    clan_data = await get_clan(client, redis)
    members = clan_data.get("memberList", [])
    war_data = await get_war(client, redis)
    war_state = war_data.get("state", "notInWar")
    war_members = war_data.get("clan", {}).get("members", []) if war_state == "inWar" else []
    
    # Create activity scores for each member
    member_activity = []
    
    for member in members:
        tag = member.get("tag")
        name = member.get("name", "Unknown")
        
        # Donation score
        donations = member.get("donations", 0)
        
        # CoC API does not report last online time.
        last_seen = None
        
        # War attacks
        war_attacks = 0
        if war_state == "inWar":
            war_member = next((m for m in war_members if m.get("tag") == tag), None)
            if war_member and war_member.get("attacks"):
                war_attacks = len(war_member.get("attacks", []))
        
        # Combined activity score (higher = more active)
        activity_score = donations + (war_attacks * 10)
        
        member_activity.append({
            "name": name,
            "tag": tag,
            "donations": donations,
            "lastSeen": last_seen,
            "warAttacks": war_attacks,
            "activityScore": activity_score,
            "townHallLevel": member.get("townHallLevel", 0),
            "trophies": member.get("trophies", 0),
        })
    
    # Sort by activity score
    most_active = sorted(member_activity, key=lambda x: x["activityScore"], reverse=True)[:10]
    least_active = sorted(member_activity, key=lambda x: x["activityScore"])[:10]
    
    return {
        "mostActive": most_active,
        "leastActive": least_active,
    }


async def get_next_war_analysis(
    client: httpx.AsyncClient,
    redis: TTLCache,
    history: WarHistory | None = None,
    policy: SelectionStore | None = None,
    mode: str = "war",
    size: int | None = None,
) -> dict[str, Any]:
    """Evidence-based lineup. Unknown history is missing data, not zero performance."""
    clan_data = await get_clan(client, redis)
    members = clan_data.get("memberList", [])
    clan_tag = normalize_tag(settings.coc_clan_tag)
    active_group, active_wars = await get_current_cwl(client, redis, history)
    regular_archive = await asyncio.to_thread(history.regular_completed, clan_tag) if history else []
    cwl_archive = await asyncio.to_thread(historical_cwl_wars, history, clan_tag, active_group)
    history_stats = summarize_wars(regular_archive, clan_tag)
    cwl_history = summarize_wars(cwl_archive, clan_tag)
    current_players = current_cwl_players(active_group, active_wars, clan_tag)
    missed_streaks = missed_war_streak([*regular_archive, *cwl_archive, *active_wars], clan_tag)
    raids = {}
    try:
        latest_raids = await get_clan_raids(client, redis)
        current_raid = latest_raids.get("currentRaid") or {}
        raids = {m.get("tag"): int(m.get("capitalResourcesLooted") or 0)
                 for m in current_raid.get("members") or [] if m.get("tag")}
    except (NotFoundError, ForbiddenError, RateLimitError, RuntimeError, TimeoutError):
        pass
    suggested_size = 15
    try:
        war_data = await get_regular_war(client, redis)
        current_state = war_data.get("state", "unknown")
        suggested_size = max(5, min(50, int(war_data.get("teamSize") or 15)))
    except (NotFoundError, ForbiddenError, RateLimitError, RuntimeError, TimeoutError):
        current_state = "unavailable"
    suggested_size = 15 if mode == "cwl" else (size if size is not None else suggested_size)

    semaphore = asyncio.Semaphore(5)

    async def get_full_player(member: dict[str, Any]) -> dict[str, Any]:
        async with semaphore:
            try:
                return await get_player(client, redis, member["tag"])
            except (NotFoundError, ForbiddenError, RateLimitError, RuntimeError, TimeoutError):
                logger.warning("Full player details unavailable for %s", member.get("tag"))
                return {}

    profiles = await asyncio.gather(*(get_full_player(member) for member in members))
    ranking = []
    for member, profile in zip(members, profiles):
        if tag := member.get("tag"):
            ranking.append(lineup_player(member, profile, history_stats.get(tag), cwl_history.get(tag),
                                         current_players.get(tag), raids.get(tag), missed_streaks.get(tag, 0)))
    if policy:
        selected = score_and_categorize(
            ranking, policy.weights(mode), policy.get_preferences(clan_tag),
            mode=mode, size=suggested_size,
        )
        current_members = {player["tag"] for player in ranking}
        other_participants = [{"tag": tag, "name": progress.get("name") or tag, "cwlCurrent": progress}
                              for tag, progress in current_players.items() if tag not in current_members]
        selected["categories"]["bonus"] = cwl_bonus_candidates(
            [*selected["categories"]["bonus"], *other_participants])
    else:
        ranking.sort(key=lambda m: (m["warPreference"] != "in", -m["warReadiness"],
                                   -(m["townHallLevel"] or 0)))
        selected = {"recommendedLineup": ranking, "recommendedSize": suggested_size}
    return {
        **selected,
        "clanName": clan_data.get("name"),
        "clanTag": clan_data.get("tag"),
        "cwlState": active_group["state"],
        "cwlSeason": {key: active_group.get(key) for key in
                      ("seasonId", "state", "partial", "apiSeason", "registeredMembers")},
        "currentWarState": current_state,
        "topTen": selected["recommendedLineup"][:10],
        "historyKnown": bool(history_stats),
        "observedWarCount": len(regular_archive) + len(cwl_archive),
        "analysisFactors": {
            "lastWarPerformance": "Только сохранённые завершённые войны: пропуски, звёзды и уровень цели. Неизвестное не считается нулём.",
            "combatReadiness": "КВ: опыт, герои, снаряжение и лига среди той же TH. ЛВК: 80% сила TH, 20% относительная прокачка. Опыт — косвенный сигнал, не уровни зданий.",
            "warReadiness": "Сравнивай вклад компонентов в таблице весов. Пропуски и уровень цели учитываются только при наличии истории.",
            "sortedBy": "Категория доступности, затем взвешенный балл по имеющимся сигналам",
        },
    }


def lineup_player(member, profile, previous, cwl_previous, current=None, raid_loot=None, missed_streak=0):
    """Build the same inputs for live ratings and persisted rating snapshots."""
    town_hall = int(profile.get("townHallLevel") or member.get("townHallLevel") or 0)
    heroes_level = sum(int(hero.get("level", 0)) for hero in profile.get("heroes") or []
                       if hero.get("village", "home") == "home")
    equipped = [item for item in profile.get("heroEquipment") or [] if item.get("level")]
    equipment_level = sum(int(item["level"]) for item in equipped)
    combat_score = round(min(60, town_hall * 3.3) + min(25, heroes_level / 20)
                         + min(15, equipment_level / 20), 1)
    prior_readiness = previous.get("warReadiness") if previous else None
    cwl = cwl_previous or {}
    return {
        "name": member.get("name") or "Unknown", "tag": member["tag"], "townHallLevel": town_hall,
        "trophies": member.get("trophies", 0), "expLevel": profile.get("expLevel") or member.get("expLevel"),
        "warStars": profile.get("warStars"), "donations": member.get("donations"),
        "warPreference": profile.get("warPreference", "unknown"),
        "role": profile.get("role") or member.get("role") or "member", "raidLoot": raid_loot,
        "missedWarsInARow": missed_streak, "missedThisCWL": bool(current and current["missedAttacks"]),
        "cwlCurrent": current, "cwlHistory": cwl, "cwlWars": cwl.get("wars", 0),
        "cwlAverageStars": cwl.get("averageStars"), "cwlMissedAttacks": cwl.get("missedAttacks"),
        "league": ((profile.get("leagueTier") or profile.get("league")
                    or member.get("leagueTier") or member.get("league") or {}).get("name", "Unknown")),
        "heroesLevel": heroes_level if profile else None,
        "heroEquipmentScore": equipment_level if profile else None,
        "heroEquipmentCount": len(equipped) if profile else None,
        "history": previous, "historyKnown": previous is not None,
        "observedWars": previous["wars"] if previous else 0,
        "missedAttacks": previous["missedAttacks"] if previous else None,
        "reliabilityPct": previous["reliabilityPct"] if previous else None,
        "averageStars": previous["averageStars"] if previous else None, "combatReadiness": combat_score,
        "warReadiness": round(0.45 * combat_score + 0.55 * prior_readiness, 1)
        if prior_readiness is not None else combat_score,
    }
