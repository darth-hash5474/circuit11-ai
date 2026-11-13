"""Settings come from environment variables."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _int(name: str, default: int) -> int:
    try:
        return max(0, int(os.environ.get(name, default)))
    except ValueError:
        return default


@dataclass(frozen=True)
class Config:
    data_dir: Path
    claude_key: str = ""
    claude_model: str = "claude-haiku-5-5"
    resend_key: str = ""
    from_email: str = ""
    public_url: str = "https://tools.circuit11.com"       # where visitors' browsers reach this tool (no trailing slash)
    base_path: str = ""                              # BASE_PATH: where it is mounted, e.g. /receptionist
    daily_model_calls: int = 2000                    # ceiling on model calls per day, across every business
    daily_chats_per_business: int = 300              # ceiling on visitor messages per business per day
    messages_per_visitor: int = 20                   # per visitor per 10 minutes


def load() -> Config:
    return Config(
        data_dir=Path(os.environ.get("DATA_DIR", "data")),
        claude_key=os.environ.get("ANTHROPIC_API_KEY", "").strip(),
        claude_model=os.environ.get("CLAUDE_MODEL", "").strip() or "claude-haiku-5-5",
        resend_key=os.environ.get("RESEND_API_KEY", "").strip(),
        from_email=os.environ.get("FROM_EMAIL", "").strip(),
        public_url=os.environ.get("PUBLIC_URL", "https://tools.circuit11.com").strip().rstrip("/"),
        base_path=os.environ.get("BASE_PATH", "").strip().rstrip("/"),
        daily_model_calls=_int("DAILY_MODEL_CALLS", 2000),
        daily_chats_per_business=_int("DAILY_CHATS_PER_BUSINESS", 300),
        messages_per_visitor=_int("MESSAGES_PER_VISITOR", 20),
    )
