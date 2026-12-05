"""Templates and the page model, shared by the public pages (`web/app.py`) and the account
pages (`web/accounts.py`)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape

from web import content
from web.settings import WebSettings

HERE = Path(__file__).resolve().parent
STATIC_DIR = HERE / "static"
TRANSCRIPT_FILE = HERE / "tools" / "data" / "vo-full.json"

env = Environment(
    loader=FileSystemLoader(HERE / "templates"),
    autoescape=select_autoescape(["html", "xml"]),
    trim_blocks=True,
    lstrip_blocks=True,
)


@dataclass(frozen=True)
class Page:
    path: str
    template: str
    title: str
    description: str
    indexed: bool = True  # in the sitemap, and no `noindex`
    motion: bool = False  # loads GSAP
    variant: str = ""


@lru_cache(maxsize=1)
def transcript() -> tuple[str, ...]:
    """The video's voiceover, one paragraph per scene (the same text as the captions)."""
    return tuple(str(x["text"]) for x in json.loads(TRANSCRIPT_FILE.read_text()))


def render(page: Page, settings: WebSettings, **extra: Any) -> str:
    site = settings.web_site_url
    app_url = settings.web_app_url or site
    return env.get_template(page.template).render(
        page=page,
        site_url=site,
        app_url=app_url,
        canonical=site + page.path,
        demo_url=settings.web_demo_url,
        accounts_live=settings.accounts_live,
        signin_url=f"{app_url}/auth/github/start",
        uploads_live=False,  # phase 3: the action's dashboard upload
        links=content.LINKS,
        c=content,
        transcript=transcript(),
        **extra,
    )
