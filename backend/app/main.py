import asyncio
import logging
import os
from contextlib import asynccontextmanager
from typing import AsyncIterator

import httpx
from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field
from app.cache import TTLCache
from app.cwl_planner_routes import router as cwl_planner_router

from app.coc_client import (
    ForbiddenError,
    InvalidTagError,
    NotFoundError,
    RateLimitError,
    UnauthorizedError,
    get_clan,
    get_player,
    get_war,
    get_regular_war,
    get_current_cwl,
    get_clan_members,
    get_clan_activity_report,
    get_clan_raids,
    get_clan_games,
    get_player_activity,
    get_next_war_analysis,
    get_cwl_summary,
    historical_cwl_wars,
    normalize_tag,
    encode_tag,
)
from app.settings import settings, validate_settings
from app.war_history import WarHistory, completed_for_clan
from app.hall import hall_of_fame
from app.progress import ProgressStore
from app.player_metrics import build_metric_snapshots
from app.ranked import ranked_report
from app.matchups import matchup_report
from app.selection import SelectionStore
from app.account_strength import rank as rank_accounts
from app.key_manager import KeyManager
from app.extended_history import RaidHistory, defense
from app.coc_client import fetch_with_cache

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
logger = logging.getLogger(__name__)


async def collect_war_history(
    client: httpx.AsyncClient, cache: TTLCache, history: WarHistory
) -> None:
    """CWL collection must continue even if the ordinary-war endpoint fails."""
    while True:
        try:
            regular = await get_regular_war(client, cache)
            if history.save({**regular, "_warKind": "war"}):
                logger.info("Saved regular clan war snapshot")
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("Regular war unavailable; still collecting CWL")
        try:
            group, cwl_wars = await get_current_cwl(client, cache, history)
            from app.cwl_scout import collect
            await collect(client, cache, history, normalize_tag(settings.coc_clan_tag), group)
            if cwl_wars:
                logger.info("Reviewed %s CWL wars", len(cwl_wars))
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("CWL collection unavailable; will retry")
        await asyncio.sleep(300)


async def collect_player_progress(client: httpx.AsyncClient, cache: TTLCache, store: ProgressStore,
                                  history: WarHistory, policy: SelectionStore):
    """Snapshot all clan members at most once per day; retry transient failures."""
    await asyncio.sleep(30)
    while True:
        try:
            clan = await get_clan(client, cache)
            roster = [member for member in clan.get("memberList") or [] if member.get("tag")]
            semaphore = asyncio.Semaphore(3)

            async def sample(member: dict):
                async with semaphore:
                    try:
                        profile = await get_player(client, cache, member["tag"])
                        await asyncio.to_thread(store.record, profile)
                        return profile
                    except Exception:
                        logger.warning("Could not collect one player snapshot")
                        return {}

            profiles = await asyncio.gather(*(sample(member) for member in roster))
            clan_tag = normalize_tag(settings.coc_clan_tag)
            group, _ = await get_current_cwl(client, cache, history)
            ordinary, cwl = await asyncio.gather(
                asyncio.to_thread(history.regular_completed, clan_tag),
                asyncio.to_thread(historical_cwl_wars, history, clan_tag, group),
            )
            metrics = await asyncio.to_thread(build_metric_snapshots, clan_tag, roster, profiles,
                                              {"war": ordinary, "cwl": cwl}, policy)
            await asyncio.to_thread(store.record_metrics, metrics)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("Player progress snapshot unavailable; will retry")
        await asyncio.sleep(6 * 3600)


async def collect_raids(client, cache, store):
    while True:
        try:
            payload = await fetch_with_cache(client, cache, "raid-history:" + settings.coc_clan_tag,
                settings.coc_api_base + "/clans/" + encode_tag(settings.coc_clan_tag) + "/capitalraidseasons")
            store.save(settings.coc_clan_tag, payload.get("items", []))
        except Exception:
            logger.warning("Raid collection unavailable; history preserved")
        await asyncio.sleep(21600)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    missing = validate_settings()
    if missing:
        logger.error("Missing required environment variables: %s", ", ".join(missing))
        raise SystemExit(1)
    logger.info("Environment validation passed")

    redis = TTLCache()
    timeout = httpx.Timeout(settings.request_timeout_seconds)
    headers = {"Authorization": "Bearer " + str(settings.coc_token)}
    client = httpx.AsyncClient(headers=headers, timeout=timeout)
    if settings.coc_auto_keys:
        client.key_manager = KeyManager(settings, client, os.environ.get("COC_KEY_STATE_PATH", "/data/coc_keys.json"))
        await client.key_manager.recover()

    app.state.redis = redis
    app.state.http_client = client
    history_path = os.environ.get("WAR_HISTORY_DB_PATH", "/data/war_history.db")
    app.state.history = WarHistory(history_path)
    app.state.raids = RaidHistory(history_path)
    raid_poller = asyncio.create_task(collect_raids(client, redis, app.state.raids))
    app.state.progress = ProgressStore(os.environ.get("PLAYER_PROGRESS_DB_PATH", "/data/player_progress.db"))
    app.state.selection = SelectionStore(os.environ.get("SELECTION_DB_PATH", "/data/selection.db"))
    poller = asyncio.create_task(
        collect_war_history(client, redis, app.state.history),
        name="war-history-poller",
    )
    progress_poller = asyncio.create_task(
        collect_player_progress(client, redis, app.state.progress, app.state.history, app.state.selection),
        name="player-progress-poller",
    )
    logger.info("Backend startup complete; war history DB=%s", history_path)
    try:
        yield
    finally:
        poller.cancel()
        raid_poller.cancel()
        try:
            await raid_poller
        except asyncio.CancelledError:
            pass
        progress_poller.cancel()
        try:
            await progress_poller
        except asyncio.CancelledError:
            pass
        try:
            await poller
        except asyncio.CancelledError:
            pass
        await client.aclose()
        await redis.close()
        logger.info("Backend shutdown complete")


app = FastAPI(lifespan=lifespan)
app.include_router(cwl_planner_router)


def get_redis(request: Request) -> TTLCache:
    return request.app.state.redis


def get_http_client(request: Request) -> httpx.AsyncClient:
    return request.app.state.http_client


@app.get("/clan")
async def clan(request: Request, fresh: bool = False):
    redis = TTLCache() if fresh else get_redis(request)
    client = get_http_client(request)
    try:
        return await get_clan(client, redis)
    except InvalidTagError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except UnauthorizedError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except ForbiddenError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except RateLimitError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/defense/{tag}")
async def defense_profile(tag: str, request: Request):
    return defense(request.app.state.history.completed(100), settings.coc_clan_tag).get(tag, {"attacksReceived": None, "defenseIndex": None})


@app.get("/raid-history/{tag}")
async def raid_profile(tag: str, request: Request):
    try:
        data = await fetch_with_cache(get_http_client(request), get_redis(request), "raid-history:" + settings.coc_clan_tag,
                                     settings.coc_api_base + "/clans/" + encode_tag(settings.coc_clan_tag) + "/capitalraidseasons")
        request.app.state.raids.save(settings.coc_clan_tag, data.get("items", []))
    except (ForbiddenError, UnauthorizedError, RateLimitError, TimeoutError, RuntimeError):
        pass  # Preserve observed history when live API is unavailable.
    return request.app.state.raids.summary(settings.coc_clan_tag, tag)


@app.get("/account-strength")
async def account_strength(request: Request):
    roster = await clan(request)
    gate = asyncio.Semaphore(4)

    async def one(member):
        async with gate:
            try:
                return await player(member["tag"], request)
            except HTTPException as exc:
                if exc.status_code in {401, 403}:
                    raise
                return {"tag": member["tag"], "name": member.get("name"),
                        "townHallLevel": member.get("townHallLevel")}

    profiles = await asyncio.gather(*(one(m) for m in roster.get("memberList", [])))
    return {"players": rank_accounts(profiles)}


@app.get("/player/{tag}")
async def player(tag: str, request: Request):
    redis = get_redis(request)
    client = get_http_client(request)
    try:
        return await get_player(client, redis, tag)
    except InvalidTagError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except UnauthorizedError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except ForbiddenError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except RateLimitError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/war-results")
async def war_results(request: Request):
    """Stored, completed regular and CWL wars for one-time Telegram notifications."""
    clan_tag = normalize_tag(settings.coc_clan_tag)
    wars = request.app.state.history.completed(limit=50)
    return {"wars": completed_for_clan(wars, clan_tag)}


@app.get("/war")
async def war(request: Request, regular_only: bool = False):
    redis = get_redis(request)
    client = get_http_client(request)
    try:
        return await (get_regular_war if regular_only else get_war)(client, redis)
    except InvalidTagError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except UnauthorizedError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except ForbiddenError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except RateLimitError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/top-players")
async def top_players(request: Request, limit: int = 10):
    """Get top clan members by trophies."""
    redis = get_redis(request)
    client = get_http_client(request)
    try:
        return await get_clan_members(client, redis, limit=min(limit, 50))
    except InvalidTagError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except UnauthorizedError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except ForbiddenError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except RateLimitError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/cwl")
async def cwl(request: Request, current_only: bool = False):
    try:
        return await get_cwl_summary(get_http_client(request), get_redis(request), request.app.state.history, current_only=current_only)
    except UnauthorizedError as exc:
        raise HTTPException(status_code=401, detail="CWL token invalid") from exc
    except ForbiddenError as exc:
        raise HTTPException(status_code=403, detail="CWL access forbidden") from exc
    except RateLimitError as exc:
        raise HTTPException(status_code=429, detail="CWL API rate limit") from exc
    except (RuntimeError, TimeoutError) as exc:
        raise HTTPException(status_code=502, detail="CWL API unavailable") from exc


@app.get("/progress/{tag}")
async def progress(tag: str, request: Request, days: int = 7):
    if days not in {0, 7, 30}:
        raise HTTPException(status_code=422, detail="days must be 0, 7 or 30")
    try:
        profile = await get_player(get_http_client(request), get_redis(request), tag)
        request.app.state.progress.record(profile)
        ranked = await ranked_report(get_http_client(request), get_redis(request), profile)
        ranked["seasons"] = await asyncio.to_thread(request.app.state.progress.seasons, profile["tag"], ranked["seasons"])
        wars = await asyncio.to_thread(request.app.state.history.completed, 100)
        ranked["war"] = await asyncio.to_thread(matchup_report, wars, profile["tag"])
        return {**request.app.state.progress.timeline(profile["tag"], days=days), "ranked": ranked, "name": profile.get("name")}
    except InvalidTagError as exc:
        raise HTTPException(status_code=400, detail="Invalid player tag") from exc
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail="Player not found") from exc
    except UnauthorizedError as exc:
        raise HTTPException(status_code=401, detail="Invalid Clash API token") from exc
    except ForbiddenError as exc:
        raise HTTPException(status_code=403, detail="Clash API IP/token forbidden") from exc
    except RateLimitError as exc:
        raise HTTPException(status_code=429, detail="Clash API rate limited") from exc
    except (RuntimeError, TimeoutError) as exc:
        raise HTTPException(status_code=502, detail="Clash API unavailable") from exc


@app.get("/hall")
async def hall(request: Request):
    """Leaderboard by separate observable sources. No fictional games points."""
    client = get_http_client(request)
    cache = get_redis(request)
    clan = await get_clan(client, cache)
    try:
        raids = await get_clan_raids(client, cache)
    except (NotFoundError, ForbiddenError, RateLimitError, RuntimeError, TimeoutError):
        raids = {}
    return hall_of_fame(clan, request.app.state.history.completed(100),
                        raids.get("currentRaid"))


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/activity-report")
async def activity_report(request: Request):
    """Get clan activity report."""
    redis = get_redis(request)
    client = get_http_client(request)
    try:
        return await get_clan_activity_report(client, redis)
    except InvalidTagError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except UnauthorizedError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except ForbiddenError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except RateLimitError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/raids")
async def raids(request: Request):
    """Get clan raids (capital games) information."""
    redis = get_redis(request)
    client = get_http_client(request)
    try:
        return await get_clan_raids(client, redis)
    except InvalidTagError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except UnauthorizedError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except ForbiddenError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except RateLimitError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/games")
async def games(request: Request):
    """Get clan games (Clan Games) information."""
    redis = get_redis(request)
    client = get_http_client(request)
    try:
        return await get_clan_games(client, redis)
    except InvalidTagError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except UnauthorizedError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except ForbiddenError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except RateLimitError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/activity")
async def activity(request: Request):
    """Get clan members activity statistics."""
    redis = get_redis(request)
    client = get_http_client(request)
    try:
        return await get_player_activity(client, redis)
    except InvalidTagError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except UnauthorizedError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except ForbiddenError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except RateLimitError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


class PreferenceUpdate(BaseModel):
    preference: str


class WeightUpdate(BaseModel):
    metric: str
    value: float
    mode: str = "war"


class ManualLastSeenUpdate(BaseModel):
    last_seen_at: str | None = None
    reported_by: int


@app.get("/selection/weights")
async def selection_weights(request: Request, mode: str = "war"):
    try:
        return {"mode": mode, "weights": request.app.state.selection.weights(mode)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/selection/weights")
async def selection_weight_update(body: WeightUpdate, request: Request):
    try:
        return {"mode": body.mode, "weights": request.app.state.selection.set_weight(body.metric, body.value, mode=body.mode)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/selection/cwl/{tag}")
async def selection_cwl_preference(tag: str, body: PreferenceUpdate, request: Request):
    try:
        player_tag = normalize_tag(tag)
        request.app.state.selection.set_cwl(normalize_tag(settings.coc_clan_tag), player_tag,
                                            body.preference)
        return {"tag": player_tag, "preference": body.preference}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/selection/lastseen/{tag}")
async def selection_last_seen(tag: str, body: ManualLastSeenUpdate, request: Request):
    try:
        player_tag = normalize_tag(tag)
        request.app.state.selection.report_last_seen(
            normalize_tag(settings.coc_clan_tag), player_tag,
            body.last_seen_at, body.reported_by,
        )
        return {"tag": player_tag, "lastSeenSource": "reported_by_leadership",
                "lastSeenManual": body.last_seen_at}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/next-war")
async def next_war(request: Request, mode: str = "war", size: int | None = None):
    """Analyze and recommend lineup for next war."""
    if mode not in {"war", "cwl"}:
        raise HTTPException(status_code=400, detail="mode must be war or cwl")
    if size is not None and size not in range(5, 51, 5):
        raise HTTPException(status_code=400, detail="size must be 5..50 in steps of 5")
    redis = get_redis(request)
    client = get_http_client(request)
    try:
        return await redis.singleflight(f'analysis:{mode}:{size}', lambda: get_next_war_analysis(
            client, redis, request.app.state.history, request.app.state.selection, mode=mode, size=size))
    except InvalidTagError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except UnauthorizedError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except ForbiddenError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except RateLimitError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

class PlayerVerificationRequest(BaseModel):
    token: str = Field(min_length=1, max_length=256)


@app.post("/verify-player/{tag}")
async def verify_player(tag: str, body: PlayerVerificationRequest, request: Request):
    """Verify the in-game player API token without logging or retaining it."""
    try:
        player_tag = normalize_tag(tag)
    except InvalidTagError as exc:
        raise HTTPException(status_code=400, detail="Invalid tag") from exc
    client = get_http_client(request)
    url = f"{settings.coc_api_base}/players/{encode_tag(player_tag)}/verifytoken"
    try:
        response = await client.post(url, json={"token": body.token})
    except httpx.TimeoutException as exc:
        raise HTTPException(status_code=504, detail="CoC verification timed out") from exc
    except httpx.RequestError as exc:
        raise HTTPException(status_code=502, detail="CoC verification unavailable") from exc
    if response.status_code in (401, 403, 429):
        raise HTTPException(status_code=response.status_code, detail="CoC rejected verification request")
    if response.status_code != 200:
        raise HTTPException(status_code=502, detail="CoC verification error")
    return {"verified": response.json().get("status") == "ok"}

@app.get("/analytics/battles")
async def clan_battle_observations(request: Request, mode: str | None = None, town_hall: int | None = None, losses: bool = False):
    from app.clan_observations import battle_observations
    if mode not in {None, "war", "cwl"} or (town_hall is not None and not 1 <= town_hall <= 100):
        raise HTTPException(422, "Unsupported battle observation filter")
    return await asyncio.to_thread(battle_observations, request.app.state.history,
                                  normalize_tag(settings.coc_clan_tag), mode, town_hall, losses)


@app.get("/analytics/growth")
async def clan_growth(request: Request, days: int = 30):
    from app.clan_observations import growth
    if days not in (7, 30):
        raise HTTPException(422, "Unsupported observation period")
    roster = await clan(request)
    tags = [m["tag"] for m in roster.get("memberList", []) if m.get("tag")][:50]
    rows = await asyncio.to_thread(growth, request.app.state.progress.path, tags, days)
    return {"days": days, "rankedBy": "expLevel delta", "members": len(tags), "players": rows}


@app.get("/analytics/attacks/{tag}")
async def player_attack_observations(tag: str, request: Request, mode: str | None = None):
    from app.clan_observations import player_attack_log

    if mode not in {None, "war", "cwl"}:
        raise HTTPException(422, "Unsupported war mode")
    try:
        player_tag = normalize_tag(tag)
    except InvalidTagError as exc:
        raise HTTPException(422, "Invalid player tag") from exc
    return await asyncio.to_thread(player_attack_log, request.app.state.history,
                                   normalize_tag(settings.coc_clan_tag), player_tag, mode)


@app.get("/analytics/cwl-stars/{season}/{tag}")
async def archived_season_stars(season: str, tag: str, request: Request):
    import re
    if not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", season):
        raise HTTPException(422, "Invalid season")
    try:
        player = normalize_tag(tag)
    except InvalidTagError as exc:
        raise HTTPException(422, "Invalid player tag") from exc
    return await asyncio.to_thread(request.app.state.history.cwl.observed_stars,
                                  normalize_tag(settings.coc_clan_tag), season, player)


@app.get("/analytics/previous-month")
async def previous_month(request: Request, mode: str = "war"):
    from datetime import datetime, timedelta, timezone
    from app.war_history import summarize_wars

    if mode not in {"war", "cwl"}:
        raise HTTPException(422, "Unsupported mode")
    first = datetime.now(timezone.utc).date().replace(day=1)
    month = (first - timedelta(days=1)).strftime("%Y%m")
    clan = normalize_tag(settings.coc_clan_tag)
    def report():
        # Bound disk reads and explicitly identify the archive window for callers.
        archive = completed_for_clan(request.app.state.history.completed(100), clan)
        wars = [w for w in archive if str(w.get("endTime", "")).startswith(month)
                and (w.get("_warKind") or ("cwl" if w.get("_warTag") else "unknown")) == mode]
        return {"month": month[:4] + "-" + month[4:], "archiveLimit": 100,
                "players": summarize_wars(wars, clan)}
    return await asyncio.to_thread(report)
