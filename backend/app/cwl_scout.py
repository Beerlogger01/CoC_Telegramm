"""Small season-scoped profile measurements, refreshed by the existing war collector."""
import asyncio
import json
import sqlite3
import time
from contextlib import closing

from app import coc_client as coc
from app.account_strength import evaluate

DAY = 86400


def access(path, clan, season, updates=(), *, prune=False):
    now = int(time.time())
    with closing(sqlite3.connect(str(path) + ".scout", timeout=5)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS profiles(clan TEXT,season TEXT,tag TEXT,
                      checked INTEGER,data TEXT, PRIMARY KEY(clan,season,tag))""")
        if prune:
            db.execute("DELETE FROM profiles WHERE checked<?", (now-2*DAY,))
            if season is not None:
                db.execute("DELETE FROM profiles WHERE clan=? AND season<>?", (clan, season))
        db.executemany("INSERT OR REPLACE INTO profiles VALUES(?,?,?,?,?)",
                       ((clan, season, tag, now, json.dumps(profile)) for tag, profile in updates))
        return {tag: (checked, json.loads(data)) for tag, checked, data in
                db.execute("SELECT tag,checked,data FROM profiles WHERE clan=? AND season=? AND checked>=?", (clan, season, now-2*DAY))}


async def collect(client, cache, history, clan, group):
    season = group.get("seasonId")
    if group.get("state") == "unavailable":
        # Only expire old observations when the API cannot confirm the active season.
        await asyncio.to_thread(access, history.path, clan, None, prune=True)
        return
    saved = await asyncio.to_thread(access, history.path, clan, season or "", prune=True)
    if not season or group.get("state") not in {"preparation", "inWar"}:
        return
    tags = {m["tag"] for c in group.get("clans", []) if c.get("tag") != clan
            for m in c.get("members") or [] if m.get("tag")}
    now = time.time()
    due = sorted((t for t in tags if t not in saved or now-saved[t][0] > (DAY if saved[t][1] else 1800)),
                 key=lambda t: (saved.get(t, (0,))[0], t))
    updates = []
    for tag in due[:12]:
        try:
            profile = await coc.get_player(client, cache, tag)
            if profile.get("tag") != tag:
                updates.append((tag, None))
                continue
            score = evaluate(profile)
            updates.append((tag, {"name": profile.get("name"), "townHallLevel": profile.get("townHallLevel"),
                                  "measurement": {k: score[k] for k in ("coverage", "development")}}))
        except coc.NotFoundError:
            updates.append((tag, None))
        except (coc.RateLimitError, coc.ForbiddenError, coc.UnauthorizedError, RuntimeError, TimeoutError):
            break
    if updates:
        await asyncio.to_thread(access, history.path, clan, season, updates)
