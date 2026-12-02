"""SQLite history for observable player development, without invented upgrade timers."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.cwl_seasons import backup_before_migration

FIELDS = ("townHallLevel", "expLevel", "bestTrophies", "trophies", "defenseWins", "warStars", "clanCapitalContributions", "attackWins", "donations")


def compact_profile(profile: dict) -> dict:
    payload = {key: profile[key] for key in FIELDS if isinstance(profile.get(key), (int, float))}
    tier = (profile.get("leagueTier") or {}).get("name")
    if isinstance(tier, str) and tier:
        payload["leagueTierName"] = tier
    for field in ("heroes", "heroEquipment"):
        payload[field] = {
            str(item["name"]): int(item["level"])
            for item in profile.get(field) or []
            if isinstance(item, dict) and item.get("name") and isinstance(item.get("level"), int)
        }
    return payload


def compare(before: dict | None, after: dict) -> dict:
    if before is None:
        return {"historyAvailable": False, "changes": {}}
    changes = {}
    for field in FIELDS:
        old, new = before.get(field), after.get(field)
        if isinstance(old, (int, float)) and isinstance(new, (int, float)) and old != new:
            changes[field] = {"from": old, "to": new, "delta": new - old}
    for field in ("heroes", "heroEquipment"):
        a, b = before.get(field) or {}, after.get(field) or {}
        changed = {name: {"from": a[name], "to": value, "delta": value - a[name]}
                   for name, value in b.items() if name in a and value != a[name]}
        if changed:
            changes[field] = changed
    return {"historyAvailable": True, "changes": changes}


def activity_observation(before: dict, after: dict) -> dict | None:
    # Each increase proves activity somewhere between two captures. Passive
    # defenses, trophy losses and unchanged counters cannot prove a login.
    comparable = []
    increases = {}
    for key in ("attackWins", "donations", "warStars", "clanCapitalContributions"):
        old, new = before.get(key), after.get(key)
        if type(old) is int and type(new) is int and new >= old >= 0:
            comparable.append(key)
            if new > old:
                increases[key] = new - old
    if not comparable:
        return None
    return {"comparable": comparable, "increases": increases}


def compare_metrics(series: list[dict]) -> dict:
    if len(series) < 2:
        return {}
    old, new = series[0]["metrics"], series[-1]["metrics"]

    def numeric_changes(previous, latest, fields):
        return {key: {"from": previous[key], "to": latest[key],
                      "delta": round(latest[key] - previous[key], 2)}
                for key in fields if isinstance(previous.get(key), (int, float))
                and isinstance(latest.get(key), (int, float)) and previous[key] != latest[key]}

    result = {}
    strength_dimensions = ("accountStrengthVersion", "accountStrengthCoverage", "accountStrengthBasis")
    if new.get("accountStrengthBasis") and all(old.get(key) == new.get(key) for key in strength_dimensions):
        result.update(numeric_changes(old, new, ("accountStrength",)))
    if old.get("clanTag") != new.get("clanTag") or old.get("formulaVersion") != new.get("formulaVersion"):
        return result
    if activity := numeric_changes(old.get("activity", {}), new.get("activity", {}), ("donations",)):
        result["activity"] = activity
    for mode in ("war", "cwl"):
        previous, latest = old.get(mode, {}), new.get(mode, {})
        fields = ["discipline", "attackQuality", "defense"]
        if previous.get("weights") == latest.get("weights"):
            fields += ["ratingScore", "rank"]
        if changes := numeric_changes(previous, latest, fields):
            result[mode] = changes
    return result


class ProgressStore:
    """One snapshot per player/day, persisted under HA Supervisor /data."""

    def __init__(self, path: str):
        self.path = path
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "player_snapshots" in existing and "player_metric_snapshots" not in existing:
                backup_before_migration(path, ".pre-metrics-v1.bak")
            conn.execute("""CREATE TABLE IF NOT EXISTS player_snapshots(
                tag TEXT NOT NULL, day TEXT NOT NULL,
                captured TEXT NOT NULL, data TEXT NOT NULL,
                PRIMARY KEY(tag, day)
            )""")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_player_snapshots_tag_day ON player_snapshots(tag,day)")

            conn.execute("""CREATE TABLE IF NOT EXISTS ranked_seasons(
                tag TEXT NOT NULL, season INTEGER NOT NULL, data TEXT NOT NULL,
                PRIMARY KEY(tag, season))""")
            conn.execute("""CREATE TABLE IF NOT EXISTS player_metric_snapshots(
                tag TEXT NOT NULL, day TEXT NOT NULL, captured TEXT NOT NULL, data TEXT NOT NULL,
                PRIMARY KEY(tag, day)
            )""")

    def record_metrics(self, metrics_by_tag: dict[str, dict], now: datetime | None = None) -> None:
        now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        with sqlite3.connect(self.path, timeout=10) as conn:
            rows = []
            for tag, metrics in metrics_by_tag.items():
                observations = conn.execute("""SELECT day,data FROM player_snapshots
                    WHERE tag=? AND day<=? ORDER BY day DESC LIMIT 2""", (tag, now.date().isoformat())).fetchall()
                if len(observations) == 2 and observations[0][0] == now.date().isoformat():
                    current, previous = observations
                    interval = activity_observation(json.loads(previous[1]), json.loads(current[1]))
                    if interval is not None:
                        metrics = {**metrics, "activity": {**metrics.get("activity", {}), "interval": {
                            "from": previous[0], "to": current[0], **interval}}}
                rows.append((tag, now.date().isoformat(), now.isoformat(), json.dumps(metrics)))
            conn.executemany("""INSERT INTO player_metric_snapshots VALUES(?,?,?,?)
                ON CONFLICT(tag,day) DO UPDATE SET captured=excluded.captured,data=excluded.data
                WHERE excluded.captured>=player_metric_snapshots.captured
                AND (json_extract(excluded.data,'$.war.rank') IS NOT NULL
                     OR json_extract(player_metric_snapshots.data,'$.war.rank') IS NULL)""",
                rows)

    def seasons(self, tag, observed):
        """Keep the last 52 observed tournaments per player across restarts."""
        with sqlite3.connect(self.path, timeout=10) as conn:
            if observed:
                conn.execute("BEGIN IMMEDIATE")
            for item in observed:
                prior = conn.execute("SELECT data FROM ranked_seasons WHERE tag=? AND season=?",
                                     (tag, item["id"])).fetchone()
                record = json.loads(prior[0]) if prior else {}
                record.update({k:v for k,v in item.items() if v is not None})
                conn.execute("INSERT OR REPLACE INTO ranked_seasons VALUES (?,?,?)",
                             (tag, item["id"], json.dumps(record)))
            if observed:
                conn.execute("""DELETE FROM ranked_seasons WHERE tag=? AND season NOT IN
                (SELECT season FROM ranked_seasons WHERE tag=? ORDER BY season DESC LIMIT 52)""", (tag,tag))
            return [json.loads(row[0]) for row in conn.execute(
                "SELECT data FROM ranked_seasons WHERE tag=? ORDER BY season DESC", (tag,))]

    def record(self, profile: dict, now: datetime | None = None) -> dict:
        tag = profile.get("tag")
        if not isinstance(tag, str) or not tag.startswith("#"):
            raise ValueError("Verified game tag required")
        now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        day = now.date().isoformat()
        current = compact_profile(profile)
        with sqlite3.connect(self.path, timeout=10) as conn:
            baseline = conn.execute(
                "SELECT day,data FROM player_snapshots WHERE tag=? AND day<? ORDER BY day DESC LIMIT 1",
                (tag, day),
            ).fetchone()
            conn.execute("""INSERT INTO player_snapshots(tag,day,captured,data) VALUES(?,?,?,?)
            ON CONFLICT(tag,day) DO UPDATE SET captured=excluded.captured,data=excluded.data
            WHERE excluded.captured>=player_snapshots.captured""",
            (tag, day, now.isoformat(), json.dumps(current)))
        result = compare(json.loads(baseline[1]) if baseline else None, current)
        return {"tag": tag, "name": profile.get("name"), "snapshotDay": day,
                "comparisonDay": baseline[0] if baseline else None, **result}


    def timeline(self, tag: str, days: int = 7, now: datetime | None = None) -> dict:
        """Show observed differences across calendar days, one series per game tag.

        0 means all time. Missing historical snapshots are never reconstructed.
        """
        if days not in {0, 7, 30}:
            raise ValueError("days must be 0, 7 or 30")
        now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        since = (now - timedelta(days=days - 1)).date().isoformat() if days else None
        with sqlite3.connect(self.path, timeout=10) as conn:
            rows = conn.execute("""SELECT day,data FROM player_snapshots
                WHERE tag=? AND day>=? AND day<=? ORDER BY day""",
                (tag, since or "", now.date().isoformat())).fetchall()
            metric_rows = conn.execute("""SELECT day,data FROM player_metric_snapshots
                WHERE tag=? AND day>=? AND day<=? ORDER BY day""",
                (tag, since or "", now.date().isoformat())).fetchall()
        series = [{"day": day, "metrics": json.loads(data)} for day,data in rows]
        metric_series = [{"day": day, "metrics": json.loads(data)} for day, data in metric_rows]
        before = series[0]["metrics"] if len(series) > 1 else None
        latest = series[-1]["metrics"] if series else {}
        result = compare(before, latest)
        tier_days = [{"day": r["day"], "tier": r["metrics"]["leagueTierName"]} for r in series
                     if r["metrics"].get("leagueTierName")]
        return {"tierDays": tier_days, "tag": tag, "snapshotDay": series[-1]["day"] if series else None,
                "comparisonDay": series[0]["day"] if len(series) > 1 else None,
                "snapshotCount": len(series), "series": series, "metricSeries": metric_series,
                "metricComparisonDay": metric_series[0]["day"] if len(metric_series) > 1 else None,
                "metricChanges": compare_metrics(metric_series), **result}
