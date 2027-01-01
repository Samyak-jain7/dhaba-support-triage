"""Clean-process checks using only files shipped with the service."""

import os
import subprocess
import sys

import pytest


@pytest.fixture
def clean_env(tmp_path):
    return {"HOME": str(tmp_path), "PATH": os.environ["PATH"], "PYTHONNOUSERSITE": "1"}


@pytest.mark.parametrize(("override", "expected"), [
    (None, "claude-haiku-5-5"),
    ("claude-sonnet-5-6", "claude-sonnet-5-6"),
    ("unknown", None),
])
def test_model_selection_at_startup(clean_env, override, expected):
    if override:
        clean_env["CLAUDE_MODEL"] = override
    proc = subprocess.run(
        [sys.executable, "-c", "from app.model import MODEL; print(MODEL)"],
        env=clean_env, capture_output=True, text=True, timeout=15,
    )
    if expected is None:
        assert proc.returncode != 0 and "CLAUDE_MODEL" in proc.stderr
    else:
        assert proc.returncode == 0 and proc.stdout.strip() == expected
