"""Last displayed effective recommendation before a confirmed CWL war starts."""
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone


def observe(path, clan, plan, now=None):
    season = plan.get("seasonId")
    if not season:
        return
    now = now or datetime.now(timezone.utc)
    with closing(sqlite3.connect(str(path)+".forecasts")) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS forecasts
            (clan TEXT, season TEXT, start TEXT, enemy TEXT, captured TEXT, lineup TEXT, score REAL,
             PRIMARY KEY(clan,season,start,enemy))""")
        for r in plan.get("rounds", []):
            if not r.get("confirmedSchedule") or not r.get("startTime") or not r.get("enemyTag"):
                continue
            key = clan, season, r["startTime"], r["enemyTag"]
            if r.get("state") == "preparation" and len(r.get("lineup", [])) == 15:
                try:
                    start = datetime.strptime(r["startTime"], "%Y%m%dT%H%M%S.%fZ").replace(tzinfo=timezone.utc)
                except ValueError:
                    continue
                if now >= start:
                    continue
                players = {p["tag"]:p["name"] for p in r["lineup"]}
                if len(players) == 15:
                    db.execute("INSERT OR REPLACE INTO forecasts VALUES(?,?,?,?,?,?,?)",
                               (*key,now.isoformat(),json.dumps(players),r.get("expectedStars")))
            elif r.get("state") == "warEnded" and len(r.get("actual", {})) == 15:
                old = db.execute("SELECT lineup,score FROM forecasts WHERE clan=? AND season=? AND start=? AND enemy=?",key).fetchone()
                if old:
                    proposed, actual = json.loads(old[0]), r["actual"]
                    r["comparison"] = {"absent":[n for t,n in proposed.items() if t not in actual],
                                       "added":[n for t,n in actual.items() if t not in proposed],
                                       "expected":old[1]}
