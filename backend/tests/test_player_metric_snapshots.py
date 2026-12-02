from datetime import datetime, timezone

from app.player_metrics import build_metric_snapshots
from app.progress import ProgressStore
from app.selection import SelectionStore


TAG, CLAN, TARGET = "#L", "#P", "#Q"


def moment(year, month, day, hour=0):
    return datetime(year, month, day, hour, tzinfo=timezone.utc)


def war(stars, allowed):
    return {"state": "warEnded", "attacksPerMember": allowed,
            "clan": {"tag": CLAN, "members": [{"tag": TAG, "townhallLevel": 17,
                                               "attacks": [{"defenderTag": TARGET, "stars": stars}]}]},
            "opponent": {"tag": "#Y", "members": [{"tag": TARGET, "townhallLevel": 17,
                                                   "attacks": [{"defenderTag": TAG, "stars": 2}]}]}}


def test_daily_snapshots_coexist_with_observations_and_compare_modes(tmp_path):
    path = str(tmp_path / "player_progress.db")
    store = ProgressStore(path)
    policy = SelectionStore(str(tmp_path / "selection.db"))
    profile = {"tag": TAG, "townHallLevel": 17, "defenseWins": 13,
               "heroes": [{"name": "Archer Queen", "level": 80, "maxLevel": 100}]}
    roster = [{"tag": TAG, "townHallLevel": 17, "donations": 100}]
    old = build_metric_snapshots(CLAN, roster, [profile], {"war": [war(2, 2)], "cwl": []}, policy)
    assert old[TAG]["war"]["discipline"] == 50
    assert old[TAG]["war"]["attackQuality"] == 66.7
    assert old[TAG]["war"]["defense"] == 33.3
    assert old[TAG]["cwl"]["attackQuality"] is None
    assert old[TAG]["war"]["confidence"] == "low"
    assert old[TAG]["war"]["sample"]["knownTargets"] == 1
    earlier = moment(2026, 11, 12)
    store.record(profile, moment(2026, 11, 1))
    store.record_metrics(old, earlier)
    recent = moment(2026, 12, 1)
    new = build_metric_snapshots(CLAN, roster, [profile], {"war": [war(3, 2)], "cwl": [war(2, 1)]}, policy)
    store.record_metrics(new, recent)
    # A late, partial poll never overwrites a complete rating from the same UTC day.
    incomplete = {TAG: {**new[TAG], "war": {**new[TAG]["war"], "rank": None}}}
    store.record_metrics(incomplete, moment(2026, 12, 1, 23))
    store.record(profile, recent)
    store = ProgressStore(path)
    end = moment(2026, 12, 2)
    assert len(store.timeline(TAG, days=0, now=end)["series"]) == 2
    assert len(store.timeline(TAG, days=7, now=end)["metricSeries"]) == 1
    month = store.timeline(TAG, days=30, now=end)
    assert month["metricComparisonDay"] == "2026-11-12"
    assert month["metricChanges"]["war"]["attackQuality"]["delta"] == 33.3
    assert "attackQuality" not in month["metricChanges"].get("cwl", {})
    assert month["metricSeries"][-1]["metrics"]["war"]["rank"] == 1
    assert month["metricSeries"][-1]["metrics"]["cwl"]["attackQuality"] == 66.7


def test_snapshot_migration_backup_and_observed_activity_interval(tmp_path):
    import sqlite3

    path = str(tmp_path / "progress.db")
    with sqlite3.connect(path) as old:
        old.execute("CREATE TABLE player_snapshots (tag TEXT, day TEXT, captured TEXT, data TEXT, PRIMARY KEY(tag,day))")
        old.execute("INSERT INTO player_snapshots VALUES(?,?,?,?)", (
            TAG, "2026-11-28", "2026-11-28T10:00:00+00:00", '{"donations":12,"warStars":18}'))
    store = ProgressStore(path)
    backup = path + ".pre-metrics-v1.bak"
    with sqlite3.connect(backup) as old:
        assert old.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert old.execute("SELECT COUNT(*) FROM player_snapshots").fetchone() == (1,)
        assert not old.execute("SELECT name FROM sqlite_master WHERE name='player_metric_snapshots'").fetchall()
    # Donation counter reset and passive trophies/defenses cannot establish activity.
    day = moment(2026, 12, 1, 21)
    store.record({"tag": TAG, "donations": 2, "warStars": 20, "defenseWins": 8}, day)
    store.record({"tag": TAG, "donations": 1, "warStars": 18}, moment(2026, 12, 1, 3))
    store.record_metrics({TAG: {"activity": {"donations": 2}}}, day)
    series = store.timeline(TAG, days=7, now=day)["metricSeries"]
    interval = series[0]["metrics"]["activity"]["interval"]
    assert interval == {"from": "2026-11-28", "to": "2026-12-01",
                        "comparable": ["warStars"], "increases": {"warStars": 2}}
    assert not store.timeline(TAG, days=7, now=moment(2026, 11, 27))["series"]


def test_new_unit_invalidates_strength_comparison_even_if_coverage_is_identical(tmp_path):
    from app.progress import compare_metrics

    policy = SelectionStore(str(tmp_path / "selection.db"))
    roster = [{"tag": TAG}]
    metrics = []
    for heroes in ([{"name": "King", "level": 80, "maxLevel": 100}],
                   [{"name": "King", "level": 80, "maxLevel": 100}, {"name": "Queen", "level": 1, "maxLevel": 100}]):
        snap = build_metric_snapshots(CLAN, roster, [{"tag": TAG, "heroes": heroes, "townHallLevel": 18}],
                                      {"war": [], "cwl": []}, policy)
        metrics.append({"metrics": snap[TAG]})
    assert metrics[0]["metrics"]["accountStrength"] > metrics[1]["metrics"]["accountStrength"]
    assert "accountStrength" not in compare_metrics(metrics)
