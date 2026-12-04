"""Optional standalone LAN worker. Run one uvicorn worker on the laptop."""

import asyncio
import base64
import re
import hmac
import json
import os
import subprocess
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response

MAX_AUDIO = 2 * 1024 * 1024
MAX_SECONDS = 60


def codec(args, data):
    try:
        proc = subprocess.run(
            args, input=data, capture_output=True, timeout=15, check=True
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("Audio processing failed") from exc
    return proc.stdout


def decode_ogg(encoded):
    pcm = codec(
        [
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-protocol_whitelist",
            "pipe",
            "-f",
            "ogg",
            "-i",
            "pipe:0",
            "-map",
            "0:a:0",
            "-t",
            str(MAX_SECONDS + 1),
            "-ac",
            "1",
            "-ar",
            "16000",
            "-f",
            "s16le",
            "pipe:1",
        ],
        encoded,
    )
    if not pcm or len(pcm) > 2 * 16000 * MAX_SECONDS:
        raise ValueError("Empty or overlong audio")
    return pcm


class SpeechWorker:
    def __init__(self):
        self.model = None

    def transcribe(self, encoded, vocabulary):
        import numpy as np

        pcm = decode_ogg(encoded)
        if self.model is None:
            location = os.getenv("ASR_MODEL_DIR", "")
            if not location or not Path(location).is_dir():
                raise RuntimeError("ASR model directory not configured")
            # Must be set before importing the HF client, including AutoProcessor.
            os.environ["HF_HUB_OFFLINE"] = "1"
            os.environ["TRANSFORMERS_OFFLINE"] = "1"
            import torch
            from qwen_asr import Qwen3ASRModel

            device = os.getenv("ASR_DEVICE", "cpu")
            if device not in {"cpu", "cuda:0"} or (
                device == "cuda:0" and not torch.cuda.is_available()
            ):
                raise RuntimeError("Requested speech device unavailable")
            if device == "cpu":
                threads = int(os.getenv("ASR_CPU_THREADS", "4"))
                if not 1 <= threads <= 64:
                    raise RuntimeError("Invalid ASR_CPU_THREADS")
                torch.set_num_threads(min(threads, os.cpu_count() or 1))
            self.model = Qwen3ASRModel.from_pretrained(
                str(Path(location).resolve()),
                dtype=torch.float32 if device == "cpu" else torch.float16,
                device_map=device,
                local_files_only=True,
                max_inference_batch_size=1,
                max_new_tokens=384,
            )
        words = "Clash of Clans, Troubley, ТХ, КВ, ЛВК, трипл, деф, шары. " + vocabulary
        audio = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
        return self.model.transcribe(
            audio=(audio, 16000), language="Russian", context=words
        )[0].text

    def synthesize(self, text):
        wav = codec(["espeak-ng", "-b", "1", "-v", "ru", "--stdin", "--stdout"], text.encode())
        opus = codec(
            [
                "ffmpeg",
                "-v",
                "error",
                "-nostdin",
                "-protocol_whitelist",
                "pipe",
                "-f",
                "wav",
                "-i",
                "pipe:0",
                "-ac",
                "1",
                "-c:a",
                "libopus",
                "-b:a",
                "24k",
                "-f",
                "ogg",
                "pipe:1",
            ],
            wav,
        )
        if not 0 < len(opus) <= MAX_AUDIO:
            raise ValueError("Output exceeds speech limit")
        return opus


@asynccontextmanager
async def lifespan(app):
    key = os.getenv("SPEECH_API_KEY", "")
    if not key:
        raise RuntimeError("Set SPEECH_API_KEY before starting")
    app.state.key = key.encode()
    app.state.worker = SpeechWorker()
    app.state.job = None
    app.state.busy = False
    try:
        yield
    finally:
        if app.state.job:
            await asyncio.gather(app.state.job, return_exceptions=True)


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


async def handle(request, *, speech):
    state = request.app.state
    if not hmac.compare_digest(
        request.headers.get("authorization", "").encode(), b"Bearer " + state.key
    ):
        raise HTTPException(401)
    if state.busy or (state.job and not state.job.done()):
        raise HTTPException(429)
    state.busy = True
    try:
        data = bytearray()
        async with asyncio.timeout(10):
            async for chunk in request.stream():
                if len(data) + len(chunk) > (8192 if speech else MAX_AUDIO):
                    raise HTTPException(413)
                data.extend(chunk)
        if speech:
            try:
                text = json.loads(data)["text"]
            except (TypeError, KeyError, ValueError):
                raise HTTPException(422) from None
            if not isinstance(text, str) or not 0 < len(text) <= 1200:
                raise HTTPException(422)
            operation, values = state.worker.synthesize, (text,)
        else:
            if not data.startswith(b"OggS"):
                raise HTTPException(415)
            raw = request.headers.get("x-speech-vocabulary", "")
            if len(raw) > 3000:
                raise HTTPException(422)
            try:
                vocabulary = base64.b64decode(raw, validate=True).decode()
            except (UnicodeError, ValueError):
                raise HTTPException(422) from None
            vocabulary = ", ".join(re.findall(r"[\w#.-]{1,40}", vocabulary[:500]))
            operation, values = state.worker.transcribe, (bytes(data), vocabulary)
        def forget(completed):
            if state.job is completed:
                state.job = None
            if not completed.cancelled():
                completed.exception()  # Observe failures even after client cancellation.

        job = asyncio.create_task(asyncio.to_thread(operation, *values))
        state.job = job
        job.add_done_callback(forget)
        # A disconnected client cannot start a second inference over the running one.
        result = await asyncio.shield(job)
        return Response(result, media_type="audio/ogg") if speech else {"text": result}
    except TimeoutError:
        raise HTTPException(408) from None
    except ValueError:
        raise HTTPException(422, detail="Invalid audio") from None
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(503, detail="Speech runtime unavailable") from None
    finally:
        state.busy = False


@app.post("/transcribe")
async def transcribe(request: Request):
    return await handle(request, speech=False)


@app.post("/speech")
async def synthesize(request: Request):
    return await handle(request, speech=True)
