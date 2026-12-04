import os
import shutil
import subprocess
import threading

import pytest
from fastapi.testclient import TestClient

from speech_server import app as service

AUTH = {"Authorization": "Bearer fixture"}


def test_server_stays_lazy_and_enforces_access_and_size(monkeypatch):
    monkeypatch.setenv("SPEECH_API_KEY", "fixture")
    with TestClient(service.app) as client:
        assert service.app.state.worker.model is None
        assert client.post("/transcribe", content=b"OggS").status_code == 401
        assert (
            client.post("/transcribe", headers=AUTH, content=b"wrong").status_code
            == 415
        )
        assert (
            client.post(
                "/transcribe", headers=AUTH, content=b"OggS" + bytes(service.MAX_AUDIO)
            ).status_code
            == 413
        )
        assert (
            client.post("/speech", headers=AUTH, json={"text": "x" * 1201}).status_code
            == 422
        )
        assert service.app.state.worker.model is None


def test_speech_worker_does_not_queue_another_recording(monkeypatch):
    entered, release = threading.Event(), threading.Event()

    def transcribe(self, encoded, vocabulary):
        entered.set()
        release.wait(5)
        return "Тест"

    monkeypatch.setattr(service.SpeechWorker, "transcribe", transcribe)
    monkeypatch.setenv("SPEECH_API_KEY", "fixture")
    with TestClient(service.app) as client:
        response = []
        thread = threading.Thread(
            target=lambda: response.append(
                client.post("/transcribe", headers=AUTH, content=b"OggS")
            )
        )
        thread.start()
        try:
            assert entered.wait(2)
            assert (
                client.post(
                    "/speech", headers=AUTH, json={"text": "Очередь"}
                ).status_code
                == 429
            )
        finally:
            release.set()
            thread.join(5)
        assert response[0].json() == {"text": "Тест"}
        assert service.app.state.job is None


def test_real_ogg_decoder_and_no_audio_files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for duration in (1, 61):
        ogg = subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "anullsrc=r=16000:cl=mono",
                "-t",
                str(duration),
                "-c:a",
                "libopus",
                "-f",
                "ogg",
                "pipe:1",
            ],
            capture_output=True,
            check=True,
        ).stdout
        if duration == 1:
            assert len(service.decode_ogg(ogg)) == 32000
        else:
            with pytest.raises(ValueError):
                service.decode_ogg(ogg)
    assert os.listdir() == []


@pytest.mark.skipif(
    not shutil.which("espeak-ng"), reason="requires the local eSpeak NG runtime"
)
def test_real_russian_synthesis_roundtrip(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SPEECH_API_KEY", "fixture")
    with TestClient(service.app) as client:
        response = client.post(
            "/speech",
            headers=AUTH,
            json={"text": "Алекс, до конца ЛВК осталось две атаки."},
        )
        assert (
            response.status_code == 200
            and response.headers["content-type"] == "audio/ogg"
        )
        assert len(service.decode_ogg(response.content)) > 16000
        assert not list(tmp_path.iterdir())


def test_worker_releases_failed_recording_and_accepts_next_request(monkeypatch):
    def fail(*args):
        raise RuntimeError("private diagnostic")

    monkeypatch.setenv("SPEECH_API_KEY", "fixture")
    monkeypatch.setattr(service.SpeechWorker, "transcribe", fail)
    with TestClient(service.app) as client:
        failed = client.post("/transcribe", headers=AUTH, content=b"OggS")
        assert failed.status_code == 503 and "private diagnostic" not in failed.text
        assert service.app.state.job is None
        monkeypatch.setattr(service.SpeechWorker, "transcribe", lambda *args: "Да")
        assert client.post("/transcribe", headers=AUTH, content=b"OggS").json() == {"text": "Да"}
