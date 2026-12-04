import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from app.assistant_tools import dispatch
from app.economy import equipment_budget, ore_answer, upgrade_answer
from app.game_knowledge import CATALOG, army, card
from app.knowledge import matches, record, retrieve


def call(name, **args):
    return {
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args)},
    }


def test_read_batch_computes_independent_results_with_current_round():
    backend = AsyncMock(return_value={"currentPlace": 3})
    blocks = asyncio.run(
        dispatch(
            [
                call("current_cwl", view="overview"),
                call("equipment_cost", item="Frozen Arrow", start=1, target=3),
                call("game_catalog", query="сколько мест у 4000199"),
            ],
            backend,
        )
    )
    assert "3" in blocks[0]["answer"] and "не подтверждён" in blocks[0]["answer"]
    assert "360 блестящей, 20 светящейся" in blocks[1]["answer"]
    assert [(x["ru"], x["space"]) for x in blocks[2]["matches"]] == [
        ("Отряд шаров", 16)
    ]
    backend.assert_awaited_once_with("/cwl?current_only=true")


@pytest.mark.parametrize(
    "bad",
    [
        call("equipment_cost", item="Frozen Arrow", start=True, target=9),
        call("current_cwl", view="overview", user_id=1),
        call("game_catalog", query="x" * 161),
        call("read_file", path="/tmp/data"),
    ],
)
def test_bad_calls_rejected_before_backend_io(bad):
    backend = AsyncMock()
    with pytest.raises(ValueError):
        asyncio.run(dispatch([call("current_cwl", view="unused"), bad], backend))
    backend.assert_not_awaited()


def test_source_and_target_cost_semantics_and_unknown_income():
    assert "12000 эликсира" in upgrade_answer("Военный лагерь 1–3")
    assert "35 мин" in upgrade_answer("Военный лагерь 1–3")
    ores = equipment_budget("Frozen Arrow", 1, 3)
    assert ores["days"] is None and ores["total"] == {
        "shiny_ore": 360,
        "glowy_ore": 20,
        "starry_ore": 0,
    }
    assert "4 дн." in ore_answer("Ледяная стрела 1–3 запас 0/0/0 доход 100/5/0")
    assert " дн." not in ore_answer("Frozen Arrow 1–3 запас 0/0/0 доход 100/0/0")
    assert "0 дн." in ore_answer("Frozen Arrow 3–3 запас 0/0/0")
    assert "Допустимые" in ore_answer("Eternal Tome 18–19")
    for item in (i for i in CATALOG["items"] if i["kind"] == "equipment"):
        levels = record("equipment", item["name"])["levels"]
        for start, end in zip(levels, levels[1:]):
            assert (
                equipment_budget(item["name"], start["level"], end["level"])["total"]
                == start["upgrade_cost"]
            )


def test_squads_and_sparse_values_are_not_reconstructed_from_members():
    results = retrieve("4000206 уровень 2")["matches"]
    assert len(results) == 1 and "space" not in results[0]
    assert results[0]["squad"]["members"] == [{"troop_id": 4000023, "count": 3}]
    assert "4 × Воздушный шар" in card("Отряд шаров")
    assert not matches("4000999999")
    assert retrieve("Хранителя уровень 100")["matches"][0]["levelData"] is None


def test_exact_replacement_and_minimum_camp_path():
    async def dialogue():
        first, state = await army("армия TH19 гончие шары", {}, None, None, 0, 0)
        assert "(352 мест)" in first
        answer, updated = await army(
            "замени 5 шаров на 5 миньонов", state, None, None, 0, 0
        )
        assert "(337 мест)" in answer
        before, after = state["army"]["build"][3], updated["army"]["build"][3]
        assert (
            after["Balloon"] == before["Balloon"] - 5
            and after["Minion"] == before["Minion"] + 5
        )
        assert after["Lava Hound"] == before["Lava Hound"]
        response, preserved = await army(
            "замени 5 шаров на 99 миньонов", state, None, None, 0, 0
        )
        assert "не помещается" in response and preserved == state
        early, _ = await army("армия TH1", {}, None, None, 0, 0)
        assert early.endswith("army=u20x0")

    asyncio.run(dialogue())


def test_real_loopback_tool_exchange_and_no_network_until_use():
    """Exercises actual httpx serialization and TCP, without a model or API credentials."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from pydantic import SecretStr
    from app.inference import InferenceClient, InferenceUnavailable
    from app.settings import Settings

    requests = []

    class Server(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, self.headers.get("Authorization"), payload))
            message = {
                "tool_calls": [
                    call("equipment_cost", item="Frozen Arrow", start=1, target=3)
                ]
            }
            body = json.dumps({"choices": [{"message": message}]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Server) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            settings = Settings(
                ai_enabled=False,
                ai_base_url=f"http://127.0.0.1:{server.server_port}",
                ai_model="fixture",
                ai_api_key=SecretStr("fixture-secret"),
            )
            client = InferenceClient(settings)
            with pytest.raises(InferenceUnavailable):
                asyncio.run(client.complete("Запрос", [], {}, backend=AsyncMock()))
            assert not requests
            settings.ai_enabled = True
            assert not requests
            assert "360 блестящей" in asyncio.run(
                client.complete("Сколько?", [], {}, backend=AsyncMock())
            )
            assert len(requests) == 1
            path, key, payload = requests[0]
            assert path == "/v1/chat/completions" and key == "Bearer fixture-secret"
            assert payload["model"] == "fixture" and "fixture-secret" not in json.dumps(
                payload
            )
        finally:
            server.shutdown()
            worker.join()


def test_independent_facility_schedule_and_known_th_caps():
    from app.knowledge import th_card

    plan = upgrade_answer(
        "TH12 строителей 2; Военный лагерь 1–3; Казарма 1–2; Варвар 1–2"
    )
    assert plan.count("старт через 0 д 0 ч 0 мин 0 с") == 3
    assert "Завершение через" in plan and "эликсира" in plan
    assert "не подтверждена" in upgrade_answer("TH2 строителей 1; Военный лагерь 1–10")
    assert "Объедини" in upgrade_answer("TH19 строителей 1; Варвар 1–3; Варвар 3–4")
    assert "Королева лучниц" in th_card("лимиты TH16 heroes 1")
    assert "нет" in th_card("лимиты TH30")


def test_squad_copy_id_and_hero_components_match_the_displayed_loadout():
    async def run():
        answer, state = await army("армия TH16 с Balloon Squad", {}, None, None, 0, 0)
        assert "1 × Отряд шаров" in answer and "1x199" in answer.split("army=")[1]
        answer, _ = await army("какое снаряжение?", state, None, None, 0, 0)
        assert "Книга вечности" in answer and "2p2e4_34" in answer.split("army=h")[1]
        assert "1x199" in answer.split("army=h")[1]
        unknown, _ = await army("армия TH19 Baby Dragon Squad", {}, None, None, 0, 0)
        assert "CopyArmy" not in unknown

    asyncio.run(run())


def test_same_name_seasonal_and_permanent_unit_resolve_by_exact_id():
    for key, hp in ((4000167, 4000), (4000177, 15300)):
        card = retrieve(f"{key} уровень 1")["matches"]
        assert len(card) == 1 and card[0]["id"] == key
        assert card[0]["levelData"]["hitpoints"] == hp


def test_catalog_wins_over_contradictory_generated_content():
    from app.inference import InferenceClient
    from app.knowledge import reference
    from app.settings import Settings

    client = InferenceClient(Settings(ai_enabled=True, ai_model="future-adapter"))

    async def hallucinate(*_):
        return {
            "content": "На TH1 можно использовать 80 метателей с гоблинской магией."
        }

    client._request = hallucinate
    client.settings.ai_base_url = "http://fixture.invalid"
    evidence = reference("метатель")
    answer = asyncio.run(
        client.complete(
            "Кого открывает казарма?",
            [("А раньше?", "TH1")],
            evidence,
            backend=AsyncMock(),
        )
    )
    assert "TH16" in answer and "TH1 " not in answer and "магией" not in answer


def test_multistep_public_reports_keep_cwl_and_war_separate():
    from app.ai_analytics import gather_ai_context

    async def get(url):
        assert url == "/war?regular_only=true"
        return {
            "state": "inWar",
            "teamSize": 15,
            "clan": {"name": "FixtureA", "tag": "#AA", "stars": 10},
            "opponent": {"name": "FixtureB", "tag": "#BB", "stars": 12},
        }

    async def run():
        result = await gather_ai_context(
            "Как идёт текущая КВ? А сколько руды для Ледяной стрелы 1–3?",
            backend=get,
            bindings_store=None,
            private=False,
            user_id=1,
            group_id=2,
            previous={},
        )
        assert "FixtureB" in result.reply and "360 блестящей" in result.reply
        blocks = await dispatch([call("current_regular_war")], get)
        assert "FixtureB" in blocks[0]["answer"]

    asyncio.run(run())


def test_transliterated_catalog_names_and_russian_cases_share_stable_id():
    for text in ("ledyanaya strela", "цена Ледяной стрелы", "Frozen Arrow", "90000015"):
        assert [x["id"] for x in matches(text, "equipment")] == [90000015]


def test_layout_description_changes_recommendation_without_inventing_enemy_buildings():
    async def run():
        dense, _ = await army(
            "воздушная армия TH12, плотная застройка", {}, None, None, 0, 0
        )
        spread, _ = await army(
            "воздушная армия TH12, разреженная застройка", {}, None, None, 0, 0
        )
        assert (
            "Electro Dragon" in {x["name"] for x in matches(dense)}
            or "Электродракон" in dense
        )
        assert (
            "Электродракон" not in spread
            and "разреженной" in spread
            and "CopyArmy" in spread
        )

    asyncio.run(run())
    assert "минимум TH11" in card("Книга вечности")


def test_personal_upgrade_plan_uses_owned_home_levels_and_equipped_items():
    from app.economy import development_report
    from app.game_knowledge import RECIPES

    profile = {
        "townHallLevel": 16,
        "troops": [
            {"name": "Thrower", "level": 1},
            {"name": "Barbarian", "level": 1},
            {"name": "Wizard", "level": 4, "village": "builderBase"},
        ],
        "heroes": [
            {
                "name": "Archer Queen",
                "level": 30,
                "equipment": [{"name": "Frozen Arrow", "level": 3}],
            }
        ],
    }
    summary = development_report(profile, RECIPES[0])
    assert "Метатель 1 → 2" in summary and "на 10 бойцов" in summary
    assert "Королева лучниц 30 → 31" in summary and "Ледяная стрела 3 → 4" in summary
    assert "Варвар" not in summary and "Колдун" not in summary


def test_development_plan_respects_verified_account_and_group_visibility():
    from types import SimpleNamespace
    from app.economy import account_development

    links = SimpleNamespace(
        get_user_accounts=lambda g, u: [
            SimpleNamespace(token_verified=False, coc_player_tag="#X"),
            SimpleNamespace(token_verified=True, coc_player_tag="#A"),
            SimpleNamespace(token_verified=True, coc_player_tag="#B"),
        ]
    )
    backend = AsyncMock(return_value={"townHallLevel": 12, "troops": []})

    async def run():
        assert "личном" in await account_development(
            "мой план", {}, links, 1, 2, backend, False
        )
        backend.assert_not_awaited()
        assert "TH12" in await account_development(
            "план второго", {}, links, 1, 2, backend, True
        )
        backend.assert_awaited_once_with("/player/%23B")

    asyncio.run(run())


def test_grounded_choice_cannot_trigger_unrelated_tool_or_rewrite_facts():
    from app.inference import InferenceClient
    from app.settings import Settings

    client = InferenceClient(Settings(ai_enabled=True, ai_model="local", ai_base_url="http://fixture.invalid"))
    backend = AsyncMock()
    replies = iter([{"tool_calls": [call("current_regular_war")]}, {"content": "risk tactic"}])
    calls = []

    async def request(client, endpoint, headers, payload):
        calls.append(payload)
        assert "tools" not in payload
        return next(replies)

    client._request = request
    async def run():
        assert await client.complete("Карточка", [], {"groundedChoices": {"fact": "TH16"}}, backend=backend) == "TH16"
        assert not calls
        data = {"groundedChoices": {"tactic": "Проверь воронку.", "risk": "Учти время."}}
        assert await client.complete("Тактика", [], data, backend=backend) == "Проверь воронку."
        assert await client.complete("Что учесть?", [], data, backend=backend) == "Учти время.\nПроверь воронку."
        backend.assert_not_awaited()
        assert len(calls) == 2

    asyncio.run(run())
