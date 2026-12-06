"""Website settings (ADR 0014). Read from the environment and `.env`.

Accounts (phase 2) are off until every `GITHUB_APP_*` value, `WEB_APP_URL` and
`WEB_DATABASE_URL` are set: until then the sign-in pages say "coming soon" and no account route
exists. The client secret and the database URL are secrets: `.env` and the host's environment
only, never the repo or chat.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

LOCAL_HOSTS = ("localhost", "127.0.0.1")


def _origin(value: str, name: str) -> str:
    """An origin only: https://host[:port], or http on localhost for development. Parsed, not
    prefix-matched, so `http://localhost.evil.com` fails, and so does a path, which would
    never equal a browser's `Origin` header."""
    value = value.rstrip("/")
    problem = f"{name} must be an origin, https://host[:port] (or http://localhost for development)"
    u = urlsplit(value)
    try:
        u.port  # noqa: B018 (raises ValueError for a malformed port)
    except ValueError:
        raise ValueError(problem) from None
    scheme_ok = u.scheme == "https" or (u.scheme == "http" and u.hostname in LOCAL_HOSTS)
    extras = u.path or u.query or u.fragment or u.username or u.password
    if not (scheme_ok and u.hostname) or extras:
        raise ValueError(problem)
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
    # Phase 3: GitHub signs each webhook delivery with this (the App's "Webhook secret").
    github_app_webhook_secret: SecretStr | None = None
    web_session_days: int = Field(default=14, gt=0, le=90)
    # Phase 5: the request header that carries the client's address for rate limits, only
    # where the host overwrites it (Vercel: `x-forwarded-for`, set by the deploy bundle's entry
    # point). Unset, the socket's address is used.
    web_client_ip_header: str | None = Field(default=None, pattern=r"^[A-Za-z0-9-]{1,64}$")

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
    def webhooks_live(self) -> bool:
        """GitHub's installation webhooks need the database and the webhook secret."""
        return bool(self.web_database_url and self.github_app_webhook_secret)

    @property
    def ingest_live(self) -> bool:
        """Uploads need the database, and the app's origin: it's the tokens' audience."""
        return bool(self.web_database_url and self.web_app_url)

    @property
    def callback_url(self) -> str:
        """The OAuth callback, registered in the GitHub App's settings exactly as written."""
        return f"{self.web_app_url}/auth/github/callback"
