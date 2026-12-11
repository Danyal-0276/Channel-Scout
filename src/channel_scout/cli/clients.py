"""Build authenticated Sheets and drafting clients from runtime settings."""

import httpx

from ..config import ConfigError
from ..integrations import GoogleToken, Model, Sheets


def sheets_client(settings, client):
    return Sheets(
        client,
        settings.require("GOOGLE_SHEETS_ID"),
        GoogleToken.sheets(settings),
        approval_editor=settings.get("GMAIL_SENDER_EMAIL").strip().lower() or None,
    )


def model_clients(settings, client):
    provider = settings.get("MODEL_PROVIDER", "groq").lower()
    if provider not in {"groq", "ollama"}:
        raise ConfigError("MODEL_PROVIDER must be groq or ollama")
    default_name = "openai/gpt-oss-20b" if provider == "groq" else "qwen3.5:4b"
    local_url = settings.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
    if provider == "ollama" or settings.flag("OLLAMA_FALLBACK_ENABLED"):
        url = httpx.URL(local_url)
        if (
            url.scheme != "http"
            or url.host not in {"localhost", "127.0.0.1", "::1"}
            or url.username
            or url.password
            or url.path not in {"", "/"}
            or url.query
            or url.fragment
        ):
            raise ConfigError("OLLAMA_BASE_URL must use the local loopback address")
    primary = Model(
        client,
        provider,
        settings.get("MODEL_NAME", default_name),
        key=settings.require("GROQ_API_KEY") if provider == "groq" else "",
        local_url=local_url,
    )
    fallback = None
    if provider == "groq" and settings.flag("OLLAMA_FALLBACK_ENABLED"):
        fallback = Model(
            client,
            "ollama",
            settings.get("OLLAMA_FALLBACK_MODEL", "qwen3.5:4b"),
            local_url=local_url,
        )
    return primary, fallback
