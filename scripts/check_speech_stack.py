"""Measure a real local speech/inference installation without printing a transcript or keys."""

import argparse
import asyncio
import json
from pathlib import Path
import re
from time import monotonic

from app.inference import InferenceClient
from app.settings import Settings
from app.speech import MAX_AUDIO, SpeechClient


def tokens(value):
    return re.findall(r"[\w#]+", value.casefold().replace("ё", "е"))


def word_error_rate(actual, expected):
    target = tokens(expected)
    if not target:
        raise ValueError("Reference transcript is empty")
    previous = list(range(len(target) + 1))
    for i, word in enumerate(tokens(actual), 1):
        row = [i]
        for j, correct in enumerate(target, 1):
            row.append(
                min(
                    row[-1] + 1, previous[j] + 1, previous[j - 1] + int(word != correct)
                )
            )
        previous = row
    return round(previous[-1] / len(target), 3)


async def measure(args):
    import psutil

    settings = Settings()
    if not (settings.ai_enabled and settings.ai_voice_enabled):
        raise SystemExit(
            "Set AI_ENABLED and AI_VOICE_ENABLED for this explicit LAN test"
        )
    if args.audio.stat().st_size > MAX_AUDIO:
        raise SystemExit("Recording exceeds the add-on limit")
    clip = args.audio.read_bytes()
    if not clip.startswith(b"OggS"):
        raise SystemExit("Use a Telegram Ogg voice note with permission")
    expected = args.reference.read_text(encoding="utf-8")
    speech, model = SpeechClient(settings), InferenceClient(settings)
    processes = {pid: psutil.Process(pid) for pid in args.pid}
    peaks = {pid: 0 for pid in processes}
    stop = asyncio.Event()

    async def sample():
        while not stop.is_set():
            for pid, p in processes.items():
                peaks[pid] = max(peaks[pid], p.memory_info().rss)
            await asyncio.sleep(0.2)

    async def transcribe():
        start = monotonic()
        text = json.loads(await speech.request("transcribe", clip, "audio/ogg", 16384))[
            "text"
        ]
        return {
            "elapsed_s": round(monotonic() - start, 3),
            "wer": word_error_rate(text, expected),
            "expected_terms_present": [
                t.casefold() in text.casefold() for t in args.term
            ],
        }

    async def generate():
        start = monotonic()
        answer = await model.complete(
            "Объясни одним предложением, зачем проверять размер выборки.", [], {}
        )
        return {"elapsed_s": round(monotonic() - start, 3), "characters": len(answer)}

    monitor = asyncio.create_task(sample())
    try:
        separate = {"asr": await transcribe(), "llm": await generate()}
        a, b = await asyncio.gather(transcribe(), generate())
    finally:
        stop.set()
        await monitor
    print(
        json.dumps(
            {
                "sequential": separate,
                "concurrent": {"asr": a, "llm": b},
                "peak_sampled_rss_mib": {
                    pid: round(v / 1048576, 1) for pid, v in peaks.items()
                },
                "pid_scope": "supplied local processes only; device memory is not included",
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("audio", type=Path)
    parser.add_argument("reference", type=Path)
    parser.add_argument(
        "--pid",
        action="append",
        type=int,
        required=True,
        help="Local process ID for RSS, repeat for each server",
    )
    parser.add_argument(
        "--term",
        action="append",
        default=[],
        help="Optional expected nickname or game term",
    )
    asyncio.run(measure(parser.parse_args()))
