"""Website settings (ADR 0014). Read from the environment and `.env`.

Accounts (phase 2) are off until every `GITHUB_APP_*` value, `WEB_APP_URL` and
`WEB_DATABASE_URL` are set: until then the sign-in pages say "coming soon" and no account route
exists. The client secret and the database URL are secrets: `.env` and the host's environment
only, never the repo or chat.
"""

from __future__ import annotations

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _origin(value: str, name: str) -> str:
    value = value.rstrip("/")
    if not value.startswith(("https://", "http://localhost", "http://127.0.0.1")):
        raise ValueError(f"{name} must be https (or http://localhost for development)")
    return value


class WebSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # Where the public site is served (Cloudflare Pages). Canonical links, the sitemap and the
    # social cards use it, so the export must be given the real origin.
    web_site_url: str = "http://localhost:8001"
    # The demo dashboard: `/demo/` when the static export includes it (`make web-site`), or a
    # full URL (the standalone snapshot) in local development.
    web_demo_url: str = "/demo/"

    # Accounts (phase 2). The app's own origin: sign-in starts and ends there, and its session
    # cookie belongs to it. Locally the same server as the site.
    web_app_url: str | None = None
    # The website's own database (Neon free in production), never the gate's.
    web_database_url: SecretStr | None = None
    github_app_client_id: str | None = None
    github_app_client_secret: SecretStr | None = None
    # The App's URL name, for its install link (https://github.com/apps/<slug>).
    github_app_slug: str | None = None
    web_session_days: int = 14

    @field_validator("web_site_url")
    @classmethod
    def _site_origin(cls, value: str) -> str:
        return _origin(value, "web_site_url")

    @field_validator("web_app_url")
    @classmethod
    def _app_origin(cls, value: str | None) -> str | None:
        return None if value is None else _origin(value, "web_app_url")

    @property
    def accounts_live(self) -> bool:
        """Sign-in works only with the App, its secret, the app's address and a database."""
        return all(
            (
                self.web_app_url,
                self.web_database_url,
                self.github_app_client_id,
                self.github_app_client_secret,
            )
        )

    @property
    def callback_url(self) -> str:
        """The OAuth callback, registered in the GitHub App's settings exactly as written."""
        return f"{self.web_app_url}/auth/github/callback"
