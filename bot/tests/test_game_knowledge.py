import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.game_knowledge import CATALOG, ITEMS, RECIPES, army, army_text, card


def test_import_codes_roundtrip_and_housing_for_every_recipe():
    for recipe in RECIPES:
        th, camp, factory, troops, spells, _ = recipe
        link = army_text(recipe).split("army=")[1]
        encoded = link.removeprefix("u").split("s")
        for group, units, cap, code, base in zip(("troops", "spells"), (troops, spells),
                                                (camp, factory), encoded, (4000000, 26000000)):
            ids = {x["id"]: x for x in CATALOG["items"] if x["kind"] == group}
            decoded = {ids[base + int(id_)]["name"]: int(n)
                       for n, id_ in (item.split("x") for item in code.split("-"))}
            assert decoded == units
            assert sum(ITEMS[name]["space"] * n for name, n in decoded.items()) <= cap
            assert all(ITEMS[name]["th"] <= th for name in decoded)
    assert "TH16" in card("что за метатель") and "16" in card("что за thrower")


def test_linked_army_other_variant_and_other_account():
    async def run():
        accounts = [SimpleNamespace(coc_player_tag=t, token_verified=True) for t in ("#A", "#B")]
        bindings = SimpleNamespace(get_user_accounts=lambda g, u: accounts)
        backend = AsyncMock(side_effect=[{"townHallLevel": th} for th in (16, 16, 10)])
        state = {}
        outputs = []
        for query in ("армия с метателями", "скинь другую армию", "а для второго моего аккаунта?"):
            text, state = await army(query, state, backend, bindings, 1, 2)
            outputs.append(text)
        assert "Метатель" in outputs[0] and "Метатель" in outputs[1] and outputs[0] != outputs[1]
        assert "нет проверенного состава" in outputs[2] and backend.await_args.args == ("/player/%23B",)
        unavailable = AsyncMock(return_value={"townHallLevel": 16, "troops": [], "spells": []})
        text, _ = await army("армия с метателями", {}, unavailable, bindings, 1, 2)
        assert "CopyArmy" not in text
    asyncio.run(run())


def test_public_commands_work_without_ai(monkeypatch, tmp_path):
    from app.settings import settings
    from ui_harness import Harness

    async def run():
        h = Harness(monkeypatch, tmp_path)
        monkeypatch.setattr(settings, "ai_enabled", False)
        await h.initialize()
        try:
            await h.text("/army TH16 метатели")
            assert "10 × Метатель" in h.sends()[-1]["text"]
            await h.text("/guide вышибала")
            assert "Bowler" in h.sends()[-1]["text"]
        finally:
            await h.shutdown()
    asyncio.run(run())


def test_explicit_th_survives_alternative_with_a_linked_account():
    async def run():
        backend = AsyncMock(side_effect=AssertionError("explicit TH needs no profile"))
        bindings = SimpleNamespace(get_user_accounts=lambda *args: [SimpleNamespace(coc_player_tag="#A", token_verified=True)])
        first, state = await army("армия th16 метатели", {}, backend, bindings, 1, 2)
        second, _ = await army("другую армию", state, backend, bindings, 1, 2)
        assert "Метатель" in first and "Метатель" in second and first != second
        backend.assert_not_awaited()
    asyncio.run(run())



def test_army_context_does_not_capture_player_or_war_questions():
    async def run():
        backend = AsyncMock(side_effect=AssertionError("routing must not load a player"))
        _, state = await army("армия th16 метатели", {}, backend, None, 1, 2)
        for question in ("статистика второго аккаунта", "состав на кв тх19",
                         "сравни аккаунты тх18 и тх19", "какой рейтинг тх19"):
            assert await army(question, state, backend, None, 1, 2) is None
        text, next_state = await army("а с вышибалами?", state, backend, None, 1, 2)
        assert "Вышибала" in text and next_state["army"]["th"] == 16
        backend.assert_not_awaited()
    asyncio.run(run())


def test_guide_recognizes_russian_inflections():
    assert "Thrower" in card("справка о метателях")
    assert "Bowler" in card("что за вышибалы")



def test_tactical_advice_uses_previous_recipe_and_catalog():
    from app.game_knowledge import advice_context

    async def run():
        backend = AsyncMock(side_effect=AssertionError("no profile or network needed"))
        first, state = await army("армия th16 метатели", {}, backend, None, 1, 2)
        second, state = await army("другую армию", state, backend, None, 1, 2)
        assert first != second
        context = advice_context("как ей атаковать?", state)
        assert "12 × Метатель" in context["gameReference"]
        assert "10 × Метатель" not in context["gameReference"]
        assert "CopyArmy" not in context["gameReference"]
        assert "Thrower" in advice_context("почему метатели сильные?", {})["gameReference"]
        assert not advice_context("статистика второго аккаунта", state)
        backend.assert_not_awaited()
    asyncio.run(run())


def test_complete_offline_catalog_level_search_pages_and_non_home_tables():
    import json
    import sqlite3
    from contextlib import closing
    from app.catalog_db import DATABASE

    with closing(sqlite3.connect(f"{DATABASE.as_uri()}?mode=ro", uri=True)) as db:
        meta = dict(db.execute("SELECT * FROM metadata"))
        assert meta["revision"] == CATALOG["revision"]
        assert len(json.loads(meta["sections"])) == 29
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert db.execute("SELECT count(*) FROM translation").fetchone()[0] == 1729
    assert "dps: 210" in card("метатель уровень 2")
    assert "уровень отсутствует" in card("метатель уровень 999")
    assert "builder_leagues" in card("wood league v")
    assert "star_bonus" in card("разделы")
    assert "#16" in card("раздел troops 2")
    assert "townhall_level: 1" in card("star_bonus/#1")
    assert "нет записей" in card("раздел troops 999")


def test_equipment_localized_with_original_ids_preserved():
    from app.profile_ui import detail_text
    from app.game_knowledge import equipment_name
    names = [r for r in CATALOG["items"] if r["kind"] == "equipment"]
    assert len(names) == 43
    assert all(equipment_name(r["name"]) == r["ru"] != r["name"] for r in names)
    data = {"heroEquipment":[{"name":"Frozen Arrow","level":13},{"name":"New <Item>","level":1}]}
    rendered = detail_text(data, section="equipment")
    assert "Ледяная стрела: ур. 13" in rendered and "New &lt;Item&gt;" in rendered
    assert data["heroEquipment"][0]["name"] == "Frozen Arrow"
