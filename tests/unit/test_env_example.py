"""`cp .env.example .env` must work as it is, for Docker Compose, uvicorn --env-file and a plain shell."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ASSIGNMENTS = re.findall(r"^([A-Z_]+)=(.*)$", (ROOT / ".env.example").read_text(), re.MULTILINE)


def test_values_carry_no_inline_comments():
    """Docker Compose reads `KEY=   # comment` as the value "# comment"."""
    assert [name for name, value in ASSIGNMENTS if "#" in value or value != value.strip()] == []


def test_every_setting_is_documented_and_no_secret_is_shipped():
    documented = dict(ASSIGNMENTS)
    read_by_app = set(re.findall(r'_(?:str|bool|int|float|timezone)\("([A-Z_]+)"', (ROOT / "app" / "config.py").read_text()))
    assert read_by_app - set(documented) == set()
    assert {documented[k] for k in ("JWT_SECRET", "ADMIN_PASSWORD", "ANTHROPIC_API_KEY", "OPENAI_API_KEY")} == {""}
