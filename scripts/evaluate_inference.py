"""Cross the served model IDs with fixed evidence on/off. Run only on request."""

import argparse
import asyncio
import json
from time import monotonic

from prepare_training import load
from app.inference import InferenceClient, InferenceUnavailable
from app.settings import Settings


async def compare(models):
    settings = Settings()
    if not settings.ai_enabled:
        raise SystemExit("Для ручного испытания укажите AI_ENABLED=true.")
    cases = load()["test"]
    for model in models:
        client = InferenceClient(
            settings.model_copy(
                update={
                    "ai_model": model,
                    "ai_tools_enabled": False,
                    "ai_temperature": 0.0,
                }
            )
        )
        for case in cases:
            turns = case["messages"]
            question = next(m["content"] for m in turns if m["role"] == "user")
            fixture = next((m["content"] for m in turns if m["role"] == "system"), "")
            for grounded in (False, True):
                started = monotonic()
                result = {"model": model, "case": case["family"], "evidence": grounded}
                try:
                    data = {"gameReference": fixture} if grounded and fixture else {}
                    answer = await client.complete(question, [], data)
                    result.update(
                        answer=answer,
                        characters=len(answer),
                        reference=turns[-1]["content"],
                    )
                    if case["family"] == "imagined-spec":
                        result["expected_value_present"] = "73" in answer
                except InferenceUnavailable as exc:
                    result["error"] = exc.args[0] if exc.args else "invalid"
                result["seconds"] = round(monotonic() - started, 3)
                print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("models", nargs="+", help="Served base and adapted model IDs")
    asyncio.run(compare(parser.parse_args().models))
