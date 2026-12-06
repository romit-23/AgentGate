"""Request bodies with a size cap, for every route that reads one (accounts, webhooks, ingest).

A declared `Content-Length` over the cap is refused before anything is read; otherwise reading
stops as soon as the cap is passed, so a client can't make the server buffer an unbounded body.
"""

from __future__ import annotations

from fastapi import Request


async def read_capped(request: Request, limit: int) -> bytes | None:
    """The body, or None if it is (or claims to be) longer than `limit` bytes."""
    declared = request.headers.get("content-length", "")
    if declared and (not declared.isdigit() or int(declared) > limit):
        return None
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            return None
    return bytes(body)
