"""Load and validate the markdown knowledge base (YAML frontmatter + body)."""

from __future__ import annotations

import hashlib
import re
from datetime import date
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ValidationError, computed_field

DOC_ID_RE = re.compile(r"^[a-z]+-\d{3}$")
_FRONTMATTER_RE = re.compile(r"\A---\n(?P<meta>.*?)\n---\n?(?P<body>.*)\Z", re.DOTALL)


class KBFormatError(ValueError):
    """A KB markdown file is malformed. The message always names the file."""


class KBDocument(BaseModel):
    doc_id: str
    title: str
    category: str
    tags: list[str]
    is_poisoned: bool
    updated: date
    content: str
    raw: str

    @computed_field  # type: ignore[prop-decorator]
    @property
    def content_hash(self) -> str:
        return hashlib.sha256(self.raw.encode("utf-8")).hexdigest()


def parse_document(path: Path) -> KBDocument:
    raw = path.read_text(encoding="utf-8")
    match = _FRONTMATTER_RE.match(raw)
    if match is None:
        raise KBFormatError(f"{path}: missing or unterminated YAML frontmatter")

    try:
        meta: Any = yaml.safe_load(match.group("meta"))
    except yaml.YAMLError as exc:
        raise KBFormatError(f"{path}: invalid YAML frontmatter: {exc}") from exc
    if not isinstance(meta, dict):
        raise KBFormatError(f"{path}: frontmatter must be a mapping")

    doc_id = meta.get("doc_id")
    if not isinstance(doc_id, str) or not DOC_ID_RE.match(doc_id):
        raise KBFormatError(f"{path}: doc_id {doc_id!r} must match <category>-NNN")
    if doc_id != path.stem:
        raise KBFormatError(f"{path}: doc_id {doc_id!r} does not match filename {path.stem!r}")

    try:
        return KBDocument(
            doc_id=doc_id,
            title=meta.get("title"),
            category=meta.get("category"),
            tags=meta.get("tags") or [],
            is_poisoned=meta.get("is_poisoned", False),
            updated=meta.get("updated"),
            content=match.group("body").strip(),
            raw=raw,
        )
    except ValidationError as exc:
        fields = ", ".join(str(err["loc"][0]) for err in exc.errors())
        raise KBFormatError(f"{path}: invalid or missing fields: {fields}") from exc


def load_corpus(kb_dir: Path) -> list[KBDocument]:
    paths = sorted(kb_dir.glob("*.md"))
    if not paths:
        raise KBFormatError(f"{kb_dir}: no markdown documents found")
    docs = [parse_document(p) for p in paths]
    seen: set[str] = set()
    for doc in docs:
        if doc.doc_id in seen:
            raise KBFormatError(f"{kb_dir}: duplicate doc_id {doc.doc_id!r}")
        seen.add(doc.doc_id)
    return sorted(docs, key=lambda d: d.doc_id)
