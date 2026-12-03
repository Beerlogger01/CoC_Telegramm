"""CWL group identity and season-scoped SQLite snapshots."""
from __future__ import annotations

import json
import os
import re
import sqlite3
import tempfile
from collections.abc import Iterable
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

GROUP_STATES = {"preparation", "inWar", "ended", "warEnded"}
WAR_STATES = {"preparation": 1, "inWar": 2, "warEnded": 3}


def round_tags(group: dict) -> dict[str, int]:
    result = {}
    for number, row in enumerate(group.get("rounds") or [], 1):
        for tag in row.get("warTags") or []:
            if isinstance(tag, str) and tag.startswith("#") and tag != "#0":
                result.setdefault(tag, number)
    return result


def group_matches_clan(group: dict, clan_tag: str) -> bool:
    # The clan-specific endpoint can omit its roster. An explicit roster naming
    # only other clans or a tag assigned to two rounds contradicts that endpoint.
    clans = {row["tag"] for row in group.get("clans") or [] if row.get("tag")}
    if clans and clan_tag not in clans:
        return False
    known = round_tags(group)
    return all(known.get(tag, number) == number
               for number, row in enumerate(group.get("rounds") or [], 1)
               for tag in row.get("warTags") or [])


def group_identity(group: dict, rounds: dict[str, int]) -> tuple[str | None, str | None, str | None]:
    def value(*fields):
        return next((str(raw).strip() for field in fields
                     if isinstance(raw := group.get(field), (str, int)) and not isinstance(raw, bool)
                     and 0 < len(str(raw).strip()) <= 100), None)

    season = value("season", "seasonId")
    group_id = value("groupTag", "groupId")
    first_war = min(rounds, key=lambda tag: (rounds[tag], tag), default=None)
    season_id = (f"season:{season}" if season else f"group:{group_id}" if group_id else
                 f"war:{first_war}" if first_war else None)
    return season_id, season, group_id


def belongs_to(war: dict, clan_tag: str) -> bool:
    return any((war.get(side) or {}).get("tag") == clan_tag for side in ("clan", "opponent"))


def war_key(war: dict) -> tuple | None:
    sides = [(war.get(side) or {}).get("tag") for side in ("clan", "opponent")]
    time = war.get("startTime") or war.get("endTime")
    return (time, *sorted(sides)) if time and all(sides) else None


def _saved_war(war: dict, own: bool) -> dict:
    """Keep the results and attack evidence used by standings, ratings and matchups."""
    header = ("state", "preparationStartTime", "startTime", "endTime", "teamSize", "attacksPerMember")
    side_fields = ("tag", "name", "clanLevel", "stars", "destructionPercentage", "attacks")
    member_fields = ("tag", "name", "townhallLevel", "townHallLevel", "mapPosition", "opponentAttacks")
    attack_fields = ("attackerTag", "defenderTag", "stars", "destructionPercentage", "order", "duration")
    result = {key: war[key] for key in header if key in war}
    for side in ("clan", "opponent"):
        data = war.get(side) or {}
        compact = {key: data[key] for key in side_fields if key in data}
        if isinstance(data.get("members"), list):
            compact["members"] = [
                {**{key: member[key] for key in member_fields if key in member},
                 "attacks": [{key: attack[key] for key in attack_fields if key in attack}
                             for attack in member.get("attacks") or []]}
                for member in data["members"]
            ]
        result[side] = compact
    return result


def backup_before_migration(path: str, suffix: str) -> None:
    """Atomically publish a consistent SQLite copy, including uncheckpointed WAL."""
    destination = Path(f"{path}{suffix}")
    if destination.exists():
        return
    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as handle:
        temporary = handle.name
    try:
        with closing(sqlite3.connect(path)) as source, closing(sqlite3.connect(temporary)) as target:
            source.backup(target)
        os.replace(temporary, destination)
    finally:
        Path(temporary).unlink(missing_ok=True)


class CwlSeasons:
    def __init__(self, path: str) -> None:
        self.path = path
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            tables = {row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )}
            if "wars" in tables and "cwl_seasons" not in tables:
                backup_before_migration(path, ".pre-cwl-v1.bak")
            conn.execute("""CREATE TABLE IF NOT EXISTS cwl_seasons (
                clan_tag TEXT NOT NULL, season_id TEXT NOT NULL,
                api_season TEXT, group_id TEXT, first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
                PRIMARY KEY (clan_tag, season_id)
            )""")
            if "group_clans" not in {row[1] for row in conn.execute("PRAGMA table_info(cwl_seasons)")}:
                conn.execute("ALTER TABLE cwl_seasons ADD COLUMN group_clans TEXT")
            conn.execute("""CREATE TABLE IF NOT EXISTS cwl_rounds (
                clan_tag TEXT NOT NULL, war_tag TEXT NOT NULL, season_id TEXT NOT NULL,
                round_number INTEGER NOT NULL, state_rank INTEGER NOT NULL DEFAULT 0,
                own_war INTEGER NOT NULL DEFAULT 0, started TEXT, payload TEXT,
                PRIMARY KEY (clan_tag, war_tag),
                FOREIGN KEY (clan_tag, season_id) REFERENCES cwl_seasons(clan_tag, season_id)
            )""")
            conn.execute("""CREATE INDEX IF NOT EXISTS cwl_rounds_by_season
                ON cwl_rounds (clan_tag, season_id, round_number)""")
            conn.execute("""CREATE TABLE IF NOT EXISTS cwl_active_group (
                clan_tag TEXT PRIMARY KEY, season_id TEXT NOT NULL,
                FOREIGN KEY (clan_tag, season_id) REFERENCES cwl_seasons(clan_tag, season_id)
            )""")

    def _connect(self):
        conn = sqlite3.connect(self.path, timeout=10)
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def sync(self, clan_tag: str, group: dict, wars: list[dict]) -> tuple[str | None, list[dict], dict[str, int]]:
        """Only a currently verified group can unlock its previously saved war payloads."""
        rounds = round_tags(group)
        proposed, api_season, group_id = group_identity(group, rounds)
        if not proposed or group.get("state") not in GROUP_STATES or not group_matches_clan(group, clan_tag):
            return None, [], {}
        clan_tags = {row["tag"] for row in group.get("clans") or [] if row.get("tag")}
        # Partial rosters cannot establish a full group fingerprint.
        fingerprint = "|".join(sorted(clan_tags)) if len(clan_tags) in {6, 8} else None
        own_slots = {}
        for war in wars:
            tag = war.get("_warTag")
            if tag not in rounds or not war_key(war):
                continue
            if fingerprint and any(war[side]["tag"] not in clan_tags for side in ("clan", "opponent")):
                return None, [], {}
            if belongs_to(war, clan_tag) and own_slots.setdefault(rounds[tag], tag) != tag:
                return None, [], {}
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN IMMEDIATE")
            matches = conn.execute("""SELECT * FROM cwl_seasons WHERE clan_tag=?
                AND (season_id=? OR api_season=? OR group_id=?)""",
                (clan_tag, proposed, api_season, group_id)).fetchall()
            inferred_ids = {row["season_id"] for row in matches}
            mapped = {}
            if rounds:
                slots = ",".join("?" for _ in rounds)
                mapped = {row["war_tag"]: row for row in conn.execute(
                    f"""SELECT war_tag, season_id, round_number FROM cwl_rounds
                        WHERE clan_tag=? AND war_tag IN ({slots})""", (clan_tag, *rounds))}
                inferred_ids.update(row["season_id"] for row in mapped.values())
            if len(inferred_ids) > 1:
                return None, [], {}
            season_id = next(iter(inferred_ids), proposed)
            previous = conn.execute("""SELECT api_season,group_id,group_clans FROM cwl_seasons
                WHERE clan_tag=? AND season_id=?""", (clan_tag, season_id)).fetchone()
            if previous and ((api_season and previous["api_season"] and api_season != previous["api_season"])
                             or (group_id and previous["group_id"] and group_id != previous["group_id"])
                             or (fingerprint and previous["group_clans"] and fingerprint != previous["group_clans"])):
                return None, [], {}
            for tag, number in conn.execute("""SELECT war_tag,round_number FROM cwl_rounds
                WHERE clan_tag=? AND season_id=? AND own_war=1""", (clan_tag, season_id)):
                if own_slots.get(number, tag) != tag:
                    return None, [], {}
            if any(row["round_number"] != rounds[tag] for tag, row in mapped.items()):
                return None, [], {}
            # Overlapping pollers may finish out of order across a season change.
            active = conn.execute("""SELECT s.season_id,s.api_season FROM cwl_active_group a
                JOIN cwl_seasons s USING (clan_tag,season_id) WHERE a.clan_tag=?""",
                (clan_tag,)).fetchone()
            calendar_season = r"[0-9]{4}-(?:0[1-9]|1[0-2])(?:-01)?"
            if (active and re.fullmatch(calendar_season, active["api_season"] or "")
                    and re.fullmatch(calendar_season, api_season or "") and api_season[:7] < active["api_season"][:7]):
                return None, [], {}
            now = datetime.now(timezone.utc).isoformat()
            conn.execute("""INSERT INTO cwl_seasons
                (clan_tag,season_id,api_season,group_id,first_seen,last_seen,group_clans) VALUES (?,?,?,?,?,?,?)
                ON CONFLICT(clan_tag,season_id) DO UPDATE SET last_seen=excluded.last_seen,
                api_season=coalesce(cwl_seasons.api_season,excluded.api_season),
                group_id=coalesce(cwl_seasons.group_id,excluded.group_id),
                group_clans=coalesce(cwl_seasons.group_clans,excluded.group_clans)""",
                (clan_tag, season_id, api_season, group_id, now, now, fingerprint))
            if active is None or active["season_id"] != season_id:
                conn.execute("""INSERT INTO cwl_active_group VALUES (?,?)
                    ON CONFLICT(clan_tag) DO UPDATE SET season_id=excluded.season_id""",
                    (clan_tag, season_id))
                self._discard_enemy_details(conn, clan_tag, season_id)
            conn.executemany("""INSERT OR IGNORE INTO cwl_rounds
                (clan_tag,war_tag,season_id,round_number) VALUES(?,?,?,?)""",
                [(clan_tag, tag, season_id, number) for tag, number in rounds.items()])
            for war in wars:
                tag = war.get("_warTag")
                if tag in rounds and war_key(war) and war.get("state") in WAR_STATES:
                    self._save(conn, clan_tag, tag, season_id, rounds[tag], war)
            # A legacy snapshot can be placed only when its exact CoC war tag is
            # published by this group. Untagged history remains unassigned.
            unresolved = conn.execute("""SELECT war_tag,round_number FROM cwl_rounds
                WHERE clan_tag=? AND season_id=? AND state_rank<3""", (clan_tag, season_id)).fetchall()
            if unresolved:
                self._recover_legacy(conn, clan_tag, season_id, unresolved)
            saved = conn.execute("""SELECT war_tag,round_number,payload FROM cwl_rounds
                WHERE clan_tag=? AND season_id=?
                ORDER BY round_number,war_tag""", (clan_tag, season_id)).fetchall()
        return (season_id, [json.loads(row["payload"]) for row in saved if row["payload"]],
                {row["war_tag"]: row["round_number"] for row in saved})

    @staticmethod
    def _save(conn, clan_tag, tag, season_id, number, war) -> None:
        own = belongs_to(war, clan_tag)
        payload = {**_saved_war(war, own), "_warKind": "cwl", "_warTag": tag,
                   "_seasonId": season_id, "_round": number}
        received_attacks = sum(len(member.get("attacks") or []) for side in ("clan", "opponent")
                               for member in (war.get(side) or {}).get("members") or [])
        previous = conn.execute("""SELECT payload,state_rank FROM cwl_rounds
            WHERE clan_tag=? AND war_tag=?""", (clan_tag, tag)).fetchone()
        packed = json.dumps(payload)
        if previous[0]:
            if packed == previous[0] or WAR_STATES[war["state"]] < previous[1]:
                return
            old_war = json.loads(previous[0])
            if war_key(old_war)[1:] != war_key(war)[1:]:
                return
            # A response missing a previously observed score or destruction value
            # must not replace the more complete snapshot (even at finalization).
            for side in ("clan", "opponent"):
                incoming = next((war.get(key) or {} for key in ("clan", "opponent")
                                 if (war.get(key) or {}).get("tag") == old_war[side].get("tag")), {})
                if any(old_war[side].get(field) is not None and incoming.get(field) is None
                       for field in ("stars", "destructionPercentage")):
                    return
            if own or WAR_STATES[war["state"]] == previous[1]:
                old_attacks = sum(len(m.get("attacks") or []) for side in ("clan", "opponent")
                                  for m in (old_war.get(side) or {}).get("members") or [])
                if old_attacks > received_attacks:
                    return
        conn.execute("""UPDATE cwl_rounds SET state_rank=?,own_war=?,started=?,payload=?
            WHERE clan_tag=? AND war_tag=? AND state_rank<=?""",
            (WAR_STATES[war["state"]], int(own), war_key(war)[0], packed,
             clan_tag, tag, WAR_STATES[war["state"]]))

    def _recover_legacy(self, conn, clan_tag, season_id, unresolved) -> None:
        tags = dict(unresolved)
        slots = ",".join("?" for _ in tags)
        for row in conn.execute(f"""SELECT payload FROM wars WHERE json_valid(payload)
            AND coalesce(json_extract(payload,'$._warKind'),'cwl')='cwl'
            AND json_extract(payload,'$._warTag') IN ({slots}) ORDER BY captured""", tuple(tags)):
            war = json.loads(row[0])
            tag = war["_warTag"]
            if war_key(war) and war.get("state") in WAR_STATES:
                self._save(conn, clan_tag, tag, season_id, tags[tag], war)

    def archived(self, clan_tag: str | None = None, limit: int | None = None) -> list[dict]:
        """All completed wars involving the configured clan; retain the raw round archive separately."""
        cond, args = ("AND clan_tag=?", (clan_tag,)) if clan_tag else ("", ())
        with self._connect() as conn:
            rows = conn.execute(f"""SELECT payload FROM cwl_rounds
                WHERE own_war=1 AND state_rank=3 {cond} ORDER BY started DESC LIMIT ?""",
                (*args, limit if limit is not None else -1)).fetchall()
        return [json.loads(row[0]) for row in rows]

    def clear_active(self, clan_tag: str) -> None:
        with self._connect() as conn:
            active = conn.execute("SELECT 1 FROM cwl_active_group WHERE clan_tag=?", (clan_tag,)).fetchone()
            if active and conn.execute("DELETE FROM cwl_active_group WHERE clan_tag=?", (clan_tag,)).rowcount:
                self._discard_enemy_details(conn, clan_tag, "")

    @staticmethod
    def _discard_enemy_details(conn, clan_tag: str, retained_season: str) -> None:
        conn.execute("""UPDATE cwl_rounds
            SET payload=json_remove(payload,'$.clan.members','$.opponent.members')
            WHERE clan_tag=? AND season_id<>? AND own_war=0 AND state_rank IN (1,2,3)
            AND (json_type(payload,'$.clan.members')='array'
                 OR json_type(payload,'$.opponent.members')='array')""", (clan_tag, retained_season))

    def last_confirmed_current(self, clan_tag: str) -> str | None:
        with self._connect() as conn:
            row = conn.execute("SELECT season_id FROM cwl_active_group WHERE clan_tag=?", (clan_tag,)).fetchone()
        return row[0] if row else None

    def observed_stars(self, clan_tag, season, player_tag):
        with self._connect() as conn:
            seasons = conn.execute("SELECT season_id FROM cwl_seasons WHERE clan_tag=? AND api_season IN (?,?)",
                                   (clan_tag, season, season+"-01")).fetchall()
            rows = (conn.execute("""SELECT payload FROM cwl_rounds WHERE clan_tag=? AND season_id=?
                AND own_war=1 AND state_rank=3 ORDER BY round_number LIMIT 7""",
                (clan_tag, seasons[0][0])).fetchall() if len(seasons) == 1 else [])
        stars = []
        for (payload,) in rows:
            war = json.loads(payload)
            side = next((war[k] for k in ("clan", "opponent") if war[k]["tag"] == clan_tag), {})
            for player in side.get("members", []):
                if player["tag"] == player_tag:
                    stars.extend(a["stars"] for a in player.get("attacks", [])[:1]
                                 if type(a.get("stars")) is int and 0 <= a["stars"] <= 3)
        return {"season": season, "observedRounds": len(rows), "observedStars": sum(stars) if rows else None}

    def season_labels(self, clan_tag: str) -> dict[str, str]:
        with self._connect() as conn:
            return dict(conn.execute("""SELECT season_id,coalesce(api_season,group_id,season_id)
                FROM cwl_seasons WHERE clan_tag=?""", (clan_tag,)))


def deduplicate(wars: Iterable[dict], *, match_untagged: bool = True) -> list[dict]:
    """Preserve distinct tagged wars, reconcile their legacy copies by exact identity."""
    rows = list(wars)
    tagged_keys = {war_key(war) for war in rows if war.get("_warTag")}
    seen = set()
    result = []
    for war in rows:
        tag, key = war.get("_warTag"), war_key(war)
        if not tag and key is not None and key in tagged_keys and match_untagged:
            continue
        identity = tag or key
        if identity is not None and identity in seen:
            continue
        if identity is not None:
            seen.add(identity)
        result.append(war)
    return result
