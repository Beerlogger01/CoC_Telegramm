"""Public read-only tools. The model cannot select an endpoint, actor or SQL query."""

import asyncio
import json

from app.economy import ore_answer, upgrade_answer
from app.game_knowledge import army
from app.knowledge import retrieve
from app.reasoning import explain_round

QUERY = {"type": "string", "minLength": 1, "maxLength": 160}
LEVEL = {"type": "integer", "minimum": 1, "maximum": 200}
TOOLS = {
    "game_catalog": (
        "Найти игровые объекты и характеристики по RU/EN названию, уровню или ID.",
        {"query": QUERY},
    ),
    "equipment_cost": (
        "Посчитать руду для улучшения предмета между двумя уровнями.",
        {"item": QUERY, "start": LEVEL, "target": LEVEL},
    ),
    "upgrade_cost": (
        "Посчитать стоимость и время для здания, войска или героя.",
        {"item": QUERY, "start": LEVEL, "target": LEVEL},
    ),
    "army_recipe": (
        "Подобрать войска и заклинания для известного TH.",
        {"query": QUERY},
    ),
    "current_regular_war": ("Проверить состояние обычной КВ, соперника и счёт.", {}),
    "clan_growth": (
        "Посмотреть наблюдаемый рост за неделю или месяц.",
        {"period": {"type": "string", "enum": ["week", "month"]}},
    ),
    "war_history": (
        "Посмотреть завершённые войны или только поражения, отдельно по формату.",
        {
            "mode": {"type": "string", "enum": ["war", "cwl"]},
            "results": {"type": "string", "enum": ["all", "losses"]},
        },
    ),
    "current_cwl": (
        "Узнать положение клана и наблюдения текущего раунда ЛВК.",
        {
            "view": {
                "type": "string",
                "enum": ["overview", "unused", "ceiling", "performance"],
            }
        },
    ),
}
DESCRIPTIONS = {name: desc for name, (desc, _) in TOOLS.items()}


def definitions():
    return [
        {
            "type": "function",
            "function": {
                "name": name,
                "description": desc,
                "parameters": {
                    "type": "object",
                    "properties": params,
                    "required": list(params),
                    "additionalProperties": False,
                },
            },
        }
        for name, (desc, params) in TOOLS.items()
    ]


def arguments(call):
    if (
        not isinstance(call, dict)
        or call.get("type") != "function"
        or not isinstance(call.get("function"), dict)
    ):
        raise ValueError("Invalid call")
    fn = call["function"]
    name, raw = fn.get("name"), fn.get("arguments")
    if name not in TOOLS or not isinstance(raw, str) or len(raw) > 500:
        raise ValueError("Invalid function")
    params = TOOLS[name][1]
    args = json.loads(raw)
    if not isinstance(args, dict) or args.keys() != params.keys():
        raise ValueError("Invalid parameters")
    for key, schema in params.items():
        value = args[key]
        if schema["type"] == "integer":
            valid = (
                type(value) is int and schema["minimum"] <= value <= schema["maximum"]
            )
        else:
            valid = (
                isinstance(value, str)
                and 0 < len(value) <= schema.get("maxLength", 160)
                and ("enum" not in schema or value in schema["enum"])
            )
        if not valid:
            raise ValueError("Invalid argument")
    return name, args


async def execute(name, args, backend):
    if name == "game_catalog":
        return await asyncio.to_thread(retrieve, args["query"])
    if name in {"equipment_cost", "upgrade_cost"}:
        handler = ore_answer if name == "equipment_cost" else upgrade_answer
        return {
            "answer": await asyncio.to_thread(
                handler, f"{args['item']} {args['start']}–{args['target']}"
            )
        }
    if name == "army_recipe":
        answer, _ = await army("армия " + args["query"], {}, None, None, 0, 0)
        return {"answer": answer}
    if name in {"current_regular_war", "clan_growth", "war_history"}:
        from app.ai_analytics import gather_ai_context
        from app.ai_facts import render

        if name == "clan_growth":
            question = "кто вырос за " + (
                "неделю" if args["period"] == "week" else "месяц"
            )
        elif name == "war_history":
            question = (
                "последние поражения "
                if args["results"] == "losses"
                else "история войн "
            ) + ("лвк" if args["mode"] == "cwl" else "кв")
        else:
            question = "как идёт текущая кв"
        # These fixed public projections never accept free-form model text or actor IDs.
        result = await gather_ai_context(
            question,
            user_id=0,
            group_id=0,
            private=False,
            backend=backend,
            bindings_store=None,
            previous={},
        )
        if result.sensitive or result.choices or not result.data:
            return {"answer": "Для этой операции нет подтверждённой публичной сводки."}
        return {"answer": render(result.data)}
    facts = await backend("/cwl?current_only=true")
    return {"answer": explain_round(facts, args["view"])}


async def dispatch(calls, backend):
    if not isinstance(calls, list) or not 1 <= len(calls) <= 3:
        raise ValueError("Invalid call count")
    specs = [arguments(call) for call in calls]
    async with asyncio.timeout(18):
        pending = [
            asyncio.create_task(execute(name, args, backend)) for name, args in specs
        ]
        try:
            return await asyncio.gather(*pending)
        finally:
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
