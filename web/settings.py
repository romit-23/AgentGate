"""Website settings (ADR 0014). Read from the environment and `.env`; no secrets in phase 1."""

from __future__ import annotations

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class WebSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # Where the public site is served (Cloudflare Pages). Canonical links, the sitemap and the
    # social cards use it, so the export must be given the real origin.
    web_site_url: str = "http://localhost:8001"
    # The demo dashboard: `/demo/` when the static export includes it (`make web-site`), or a
    # full URL (the standalone snapshot) in local development.
    web_demo_url: str = "/demo/"

    @field_validator("web_site_url")
    @classmethod
    def _origin(cls, value: str) -> str:
        value = value.rstrip("/")
        if not value.startswith(("https://", "http://localhost", "http://127.0.0.1")):
            raise ValueError("web_site_url must be https (or http://localhost for development)")
        return value
