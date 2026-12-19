"""A source searches for books and fetches one of their files.

To add a source, implement `Source` and register it in `build_sources`.
"""
from __future__ import annotations

import html
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Protocol

from ebook_mcp.config import Config


def plain_text(text: str) -> str:
    """Drop HTML tags and entities and collapse whitespace."""
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", text or "")).split())


@dataclass
class BookFile:
    format: str  # "epub", "pdf", ...
    ref: str  # opaque to everyone but the source that made it


@dataclass
class Book:
    source: str
    title: str
    files: list[BookFile]
    authors: str = ""
    year: str = ""
    language: str = ""
    publisher: str = ""
    size: str = ""
    description: str = ""


@dataclass
class Page:
    books: list[Book]
    has_next: bool = False


@dataclass
class Download:
    filename: str
    media_type: str
    chunks: AsyncIterator[bytes]


class SourceError(Exception):
    """A failure with a message that is safe to show the agent."""


class Source(Protocol):
    name: str

    async def search(self, query: str, page: int, file_format: str) -> Page: ...

    async def download(self, ref: str) -> Download: ...


def build_sources(config: Config) -> dict[str, Source]:
    from ebook_mcp.sources.opds import OpdsSource
    from ebook_mcp.sources.zlib import ZlibSource

    sources: list[Source] = [OpdsSource(c) for c in config.opds]
    if config.zlib:
        sources.append(ZlibSource(config.zlib, config.data_dir))
    return {s.name: s for s in sources}
