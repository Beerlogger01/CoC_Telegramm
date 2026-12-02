import sqlite3

import pytest

from app.bindings_storage import Binding, BindingsStorage


def bind(user: int, tag: str) -> Binding:
    return Binding(user, -1001, tag, None, "Player", "2026-11-05")


def test_alt_accounts_and_primary_switch(tmp_path):
    repo = BindingsStorage(str(tmp_path / "bind.db"))
    repo.upsert_binding(bind(1, "#AAA"))
    repo.upsert_binding(bind(1, "#BBB"))
    assert repo.get_binding(-1001, 1).coc_player_tag == "#AAA"
    assert [x.coc_player_tag for x in repo.get_user_accounts(-1001, 1)] == ["#AAA","#BBB"]
    assert repo.set_primary_account(-1001, 1, "#BBB")
    assert repo.get_binding(-1001, 1).coc_player_tag == "#BBB"
    assert repo.get_user_id_by_tag(-1001, "#AAA") == 1
    assert len(repo.get_bindings_for_tags(-1001, ["#AAA","#BBB"])) == 2


def test_alt_cannot_be_stolen_and_unlink_requires_ownership(tmp_path):
    repo = BindingsStorage(str(tmp_path / "bind.db"))
    repo.upsert_binding(bind(1, "#AAA"))
    with pytest.raises(ValueError, match="already linked"):
        repo.upsert_binding(bind(2, "#AAA"))
    assert not repo.unlink_account(-1001, "#AAA", owner_id=2)
    assert repo.get_user_id_by_tag(-1001, "#AAA") == 1
    assert repo.unlink_account(-1001, "#AAA", owner_id=1)
    assert repo.get_user_id_by_tag(-1001, "#AAA") is None


def test_delete_primary_promotes_alt_and_all_delete(tmp_path):
    repo = BindingsStorage(str(tmp_path / "bind.db"))
    repo.upsert_binding(bind(1,"#AAA"))
    repo.upsert_binding(bind(1,"#BBB"))
    assert repo.unlink_account(-1001,"#AAA",owner_id=1)
    assert repo.get_binding(-1001,1).coc_player_tag == "#BBB"
    assert repo.delete_binding(-1001,1)
    assert repo.get_user_accounts(-1001,1) == []


def test_migration_of_existing_binding_preserves_primary(tmp_path):
    path = str(tmp_path / "legacy.db")
    BindingsStorage(path)
    with sqlite3.connect(path) as c:
        c.execute("DELETE FROM linked_accounts")
    restarted = BindingsStorage(path)
    assert restarted.get_user_accounts(-1001,1) == []
    restarted.upsert_binding(bind(1,"#AAA"))
    with sqlite3.connect(path) as c:
        c.execute("DELETE FROM linked_accounts")
    restarted = BindingsStorage(path)
    assert [x.coc_player_tag for x in restarted.get_user_accounts(-1001,1)] == ["#AAA"]


def test_upgrade_from_050_keeps_primary_alts_cooldowns_and_private_wal_backup(tmp_path):
    from pathlib import Path
    from contextlib import closing

    path = str(tmp_path / "bindings.db")
    repo = BindingsStorage(path)
    repo.upsert_binding(bind(1, "#OLD"))
    with closing(sqlite3.connect(path)) as old:
        old.execute("ALTER TABLE linked_accounts DROP COLUMN token_verified")
        old.execute("PRAGMA journal_mode=WAL")
        old.execute("PRAGMA wal_autocheckpoint=0")
        old.execute("INSERT INTO linked_accounts VALUES(-1001,1,'#ALT',NULL,'Player','2026-11-06')")
        old.execute("INSERT INTO reminder_cooldowns VALUES(-1001,1,'2026-11-06T09:00:00')")
        old.commit()
        assert Path(path + "-wal").stat().st_size > 32
        repo = BindingsStorage(path)
    backup = Path(path + ".pre-bindings-v1.bak")
    assert backup.stat().st_mode & 0o077 == 0
    before = backup.read_bytes()
    with closing(sqlite3.connect(backup)) as original:
        assert original.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert [r[0] for r in original.execute("SELECT coc_player_tag FROM linked_accounts ORDER BY 1")] == ["#ALT", "#OLD"]
        assert "token_verified" not in {r[1] for r in original.execute("PRAGMA table_info(linked_accounts)")}
    assert [(a.coc_player_tag, a.token_verified) for a in repo.get_user_accounts(-1001, 1)] == [
        ("#OLD", False), ("#ALT", False)]
    assert repo.get_cooldowns(-1001, [1])[1].isoformat() == "2026-11-06T09:00:00"
    assert BindingsStorage(path).get_binding(-1001, 1).coc_player_tag == "#OLD"
    assert backup.read_bytes() == before


def test_primary_reflects_token_verification_of_selected_account(tmp_path):
    from dataclasses import replace

    repo = BindingsStorage(str(tmp_path / "bindings.db"))
    first = bind(1, "#MAIN")
    repo.upsert_binding(first)
    repo.upsert_binding(replace(first, token_verified=True))
    repo.upsert_binding(first)
    repo.upsert_binding(bind(1, "#ALT"))
    assert repo.get_binding(-1001, 1).token_verified
    assert repo.get_bindings_for_group(-1001)[0].token_verified
    assert repo.set_primary_account(-1001, 1, "#ALT")
    assert not repo.get_binding(-1001, 1).token_verified
