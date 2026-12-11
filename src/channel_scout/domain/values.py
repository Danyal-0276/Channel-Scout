"""Normalize text and timestamps and build stable identifiers used across the pipeline."""

import hashlib
import json
import re
from datetime import datetime
from unicodedata import normalize

CHANNEL_ID = re.compile(r"UC[A-Za-z0-9_-]{22}\Z")

# These constants describe the same nightly window used by the sender and workbook.
OUTREACH_TIMEZONE = "Asia/Karachi"
OUTREACH_START_HOUR = 1
OUTREACH_WINDOW_LABEL = "1:00–2:00 a.m. Pakistan time"


def fingerprint(*values) -> str:
    return hashlib.sha256(
        json.dumps(values, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()


def text(value, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def place_text(value: str) -> str:
    return " ".join(normalize("NFKC", value).casefold().replace("’", "'").split())


def as_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))
