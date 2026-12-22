"""A malformed exec-form CMD silently falls back to shell form and the container never starts."""

from __future__ import annotations

import json
import re
from pathlib import Path

DOCKERFILE = Path(__file__).resolve().parents[2] / "Dockerfile"


def test_container_command_is_valid_exec_form():
    commands = re.findall(r"^CMD (.+)$", DOCKERFILE.read_text(), re.MULTILINE)
    assert len(commands) == 1
    command = json.loads(commands[0])
    assert command[:2] == ["sh", "-c"]
    assert "uvicorn app.main:app" in command[2]
