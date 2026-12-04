"""Run an opt-in dialogue comparison on the operator's configured Lemonade endpoint."""
import argparse
import asyncio
import json
from time import monotonic

from app.lemonade import LemonadeClient
from app.settings import Settings

PROMPTS = ("Хера ты запиздел", "Шутку про королеву, которая снова ушла в стену.",
           "Почему нельзя по одному рейду судить, что игрок плохо атакует?")


async def compare(models):
    for model in models:
        settings = Settings()
        if not settings.ai_enabled:
            raise SystemExit("Для этого ручного испытания укажите AI_ENABLED=true.")
        client = LemonadeClient(settings.model_copy(update={"ai_model": model}))
        for question in PROMPTS:
            started = monotonic()
            answer = await client.complete(question, [], {})
            print(json.dumps({"model": model, "question": question, "seconds": round(monotonic()-started, 2),
                              "characters": len(answer), "answer": answer}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("models", nargs="+", help="Installed Lemonade model IDs")
    asyncio.run(compare(parser.parse_args().models))
