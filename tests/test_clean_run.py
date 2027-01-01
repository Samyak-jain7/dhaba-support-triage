"""Clean-process checks using only files shipped with the service."""

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def clean_env(tmp_path):
    return {"HOME": str(tmp_path), "PATH": os.environ["PATH"], "PYTHONNOUSERSITE": "1"}


@pytest.mark.parametrize(("override", "expected"), [
    (None, "claude-haiku-5-5"),
    ("claude-sonnet-5-6", "claude-sonnet-5-6"),
    ("claude-opus-5-6", "claude-opus-5-6"),
    ("  claude-test-20990101  ", "claude-test-20990101"),
    ("", None),
    ("   ", None),
    ("invalid model", None),
])
def test_model_selection_at_startup(clean_env, override, expected):
    if override is not None:
        clean_env["CLAUDE_MODEL"] = override
    proc = subprocess.run(
        [sys.executable, "-c", "from app.model import MODEL; print(MODEL)"],
        env=clean_env, cwd=ROOT, capture_output=True, text=True, timeout=15,
    )
    if expected is None:
        assert proc.returncode != 0 and "CLAUDE_MODEL" in proc.stderr
    else:
        assert proc.returncode == 0 and proc.stdout.strip() == expected


def test_keyless_http_and_isolated_evaluation(clean_env, tmp_path):
    db = tmp_path / "demo.sqlite3"
    env = clean_env | {"TRIAGE_DB": str(db)}
    log = tmp_path / "server.log"
    with log.open("w") as stderr, subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "0"],
        cwd=ROOT, env=env, stderr=stderr,
    ) as server:
        try:
            deadline = time.monotonic() + 15
            while server.poll() is None and time.monotonic() < deadline:
                address = re.search(r"http://127\.0\.0\.1:\d+", log.read_text())
                if address:
                    break
                time.sleep(0.05)
            else:
                pytest.fail(f"Uvicorn did not start: {log.read_text()}")

            ticket = json.loads((ROOT / "fixtures/ticket.json").read_bytes())
            with httpx.Client(base_url=address.group(), trust_env=False) as client:
                schema = client.get("/openapi.json").json()
                body = schema["paths"]["/triage"]["post"]["requestBody"]["content"]["application/json"]
                assert body["examples"]["demo"]["value"] == ticket
                first = client.post("/triage", json=ticket)
                retry = client.post("/triage", json=ticket)
                assert first.status_code == retry.status_code == 200
                assert first.headers["X-Triage-Mode"] == "replay"
                assert first.headers["X-Inference"] == "synthetic"
                assert retry.headers["X-Inference"] == "stored"
                assert first.json() == retry.json()
                assert first.json()["refund"]["amount_inr"] == 249
                assert client.post("/triage", json={"tickets": [ticket]}).status_code == 422
        finally:
            if server.poll() is None:
                server.terminate()

    original = db.read_bytes()
    for policy, expected_cost in [("standard", 0), ("conservative", 120)]:
        proc = subprocess.run(
            [sys.executable, "evaluate.py", "--labels", "fixtures/reference.json",
             "--policy", policy],
            cwd=ROOT, env=env, capture_output=True, text=True, check=True, timeout=15,
        )
        result = json.loads(proc.stdout)
        assert result["sources"] == {"synthetic": 1}
        assert result["metrics"]["cost_inr"]["total"] == expected_cost
        assert db.read_bytes() == original


def test_demo_ignores_live_settings_and_uses_disposable_storage(clean_env, tmp_path):
    db = tmp_path / "existing.sqlite3"
    db.write_bytes(b"leave this file alone")
    env = clean_env | {"MODEL_MODE": "live", "REPLAY_PATH": "missing.json", "TRIAGE_DB": str(db)}
    proc = subprocess.run(
        [sys.executable, str(ROOT / "demo.py")], cwd=tmp_path, env=env,
        capture_output=True, text=True, check=True, timeout=15,
    )
    assert "POST /triage: synthetic" in proc.stdout
    assert '"amount_inr": 249' in proc.stdout
    assert "Retry: stored decision returned unchanged." in proc.stdout
    assert db.read_bytes() == b"leave this file alone"
