"""Read-only planning endpoints and bounded Clash API enrichment."""

from __future__ import annotations

import asyncio
import hashlib
from itertools import zip_longest
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, model_validator

from app import coc_client as coc
from app.cache import get_cached_json, set_cached_json
from app.cwl_planner import SIZE, build_plan, roster, town_hall
from app.settings import settings

router = APIRouter()
TEMPORARY_ERRORS = (coc.NotFoundError, coc.ForbiddenError, coc.RateLimitError,
                    coc.UnauthorizedError, RuntimeError, TimeoutError)
PROFILE_ERRORS = (*TEMPORARY_ERRORS, coc.InvalidTagError)
PlayerTag = Annotated[str, Field(pattern=r"^#[0289PYLQGRJCUV]{1,14}$")]
RoundNumber = Annotated[int, Field(ge=1, le=7)]
Readiness = Literal["ready", "out", "heroes"]
Directive = Literal["required", "preferred", "out"]
RoundInstructions = Annotated[dict[PlayerTag, Directive], Field(max_length=50)]
RoundReadiness = Annotated[dict[PlayerTag, Readiness], Field(max_length=50)]


class PlannerInputs(BaseModel):
    season: Annotated[str, Field(pattern=r"^(season|group|war):.+$", max_length=107)] | None = None
    readiness: dict[RoundNumber, RoundReadiness] = Field(default_factory=dict, max_length=7)
    instructions: dict[RoundNumber, RoundInstructions] = Field(default_factory=dict, max_length=7)

    @model_validator(mode="after")
    def validate_required_slots(self):
        if (self.instructions or self.readiness) and not self.season:
            raise ValueError("a season is required for round instructions")
        if any(list(values.values()).count("required") > SIZE for values in self.instructions.values()):
            raise ValueError("at most 15 players can be required per round")
        return self


async def _load_inputs(client, cache, history, clan_tag):
    async with asyncio.timeout(18):
        group, wars = await coc.get_current_cwl(client, cache, history, include_all=True)
    if not group.get("seasonId") or group.get("state") in {"notInWar", "ended", "warEnded"}:
        return group, wars, {}, [], {}
    if {w.get("teamSize") for w in wars if w.get("teamSize")} - {SIZE}:
        return group, wars, {}, [], {}
    clans = {c["tag"]: c for c in group.get("clans") or [] if c.get("tag")}
    own = roster(group.get("registeredMembers")) or roster(clans.get(clan_tag, {}).get("members"))
    for war in wars:
        for side in (war.get("clan") or {}, war.get("opponent") or {}):
            if side.get("tag") == clan_tag:
                for tag, member in roster(side.get("members")).items():
                    own.setdefault(tag, member)

    opponents = {tag: roster(clan.get("members")) for tag, clan in clans.items() if tag != clan_tag}
    public = {}
    profiles = {}
    if history and getattr(history, "path", None):
        from app.cwl_scout import access
        snapshots = await asyncio.to_thread(access, history.path, clan_tag, group["seasonId"])
        profiles.update({tag: data for tag, (_, data) in snapshots.items() if data})
    historical = await asyncio.to_thread(history.completed, 60) if history else []
    gate = asyncio.Semaphore(4)
    rate_limited = asyncio.Event()

    async def query_public_roster(tag):
        try:
            encoded = coc.encode_tag(tag)
            data = await coc.fetch_with_cache(client, cache, f"cwl-public-clan:{tag}",
                                              f"{settings.coc_api_base}/clans/{encoded}", recover_key=False)
            public[tag] = data.get("memberList") or []
        except PROFILE_ERRORS:
            pass

    async def query_profile(tag):
        async with gate:
            if rate_limited.is_set():
                return
            try:
                profiles[tag] = await coc.get_player(client, cache, tag)
            except (coc.RateLimitError, coc.UnauthorizedError, coc.ForbiddenError):
                rate_limited.set()
            except PROFILE_ERRORS:
                pass

    try:
        async with asyncio.timeout(3):
            await asyncio.gather(*(query_public_roster(tag) for tag, registered in opponents.items() if not registered))
    except TimeoutError:
        pass
    research = set(own)
    for enemy, registered in opponents.items():
        ranks = sorted((registered or roster(public.get(enemy))).values(),
                       key=lambda m: (-(town_hall(m) or 0), m["tag"]))
        # Keep the API budget bounded: inspect the two top threats and up to four cutoff peers.
        research.update(m["tag"] for m in [*ranks[:2], *ranks[SIZE - 2:SIZE + 2]])
        for member in ranks:
            cached = await get_cached_json(cache, f"player:{member['tag']}")
            if cached:
                profiles[member["tag"]] = cached
    # Interleave enemy and own lookups so a slow request can't starve one side entirely.
    prioritized = [tag for pair in zip_longest(sorted(research - own.keys()), sorted(own)) for tag in pair if tag]
    try:
        async with asyncio.timeout(12):
            await asyncio.gather(*(query_profile(tag) for tag in prioritized if tag not in profiles))
    except TimeoutError:
        pass
    return group, wars, profiles, historical, public


async def get_cwl_plan(client, cache, history, *, readiness=None, instructions=None, season=None):
    clan_tag = coc.normalize_tag(settings.coc_clan_tag)
    request_options = PlannerInputs(season=season, readiness=readiness or {}, instructions=instructions or {})
    fingerprint = hashlib.sha256(request_options.model_dump_json().encode()).hexdigest()
    key = f"cwl-planner:{clan_tag}:{fingerprint}"

    async def plan():
        cached = await get_cached_json(cache, key)
        if cached is not None:
            return cached
        group, wars, profiles, historical, public = await cache.singleflight(
            f"cwl-planner-inputs:{clan_tag}", lambda: _load_inputs(client, cache, history, clan_tag))
        if season and season != group.get("seasonId"):
            raise HTTPException(409, "CWL season has changed")
        result = await asyncio.to_thread(build_plan, group, wars, clan_tag, profiles, historical, public,
                                         request_options.readiness, request_options.instructions)
        if result["status"] != "unavailable":
            await set_cached_json(cache, key, result, ttl_seconds=20)
        return result

    return await cache.singleflight(key, plan)


@router.get("/cwl/planner")
async def default_plan(request: Request):
    return await evaluate_plan(PlannerInputs(), request)


@router.post("/cwl/planner/evaluate")
async def evaluate_plan(body: PlannerInputs, request: Request):
    state = request.app.state
    try:
        return await get_cwl_plan(state.http_client, state.redis, state.history,
                                  readiness=body.readiness, instructions=body.instructions, season=body.season)
    except TEMPORARY_ERRORS as exc:
        raise HTTPException(503, "CWL planning data is temporarily unavailable") from exc
