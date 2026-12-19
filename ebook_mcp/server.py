"""MCP over streamable HTTP, plus /download/<token> and /health."""
from __future__ import annotations

import asyncio
import hmac
import logging
import re
from urllib.parse import quote

from mcp.server.mcpserver import MCPServer
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response, StreamingResponse

from ebook_mcp import config as configuration
from ebook_mcp.links import Signer
from ebook_mcp.sources import Book, SourceError, build_sources

logger = logging.getLogger("ebook-mcp")
DESCRIPTION_LIMIT = 300


class ApiKey:
    """Require X-API-Key (or a Bearer token) on /mcp."""

    def __init__(self, app, key: str):
        self.app, self.key = app, key.encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"].startswith("/mcp"):
            headers = dict(scope["headers"])
            sent = headers.get(b"x-api-key") or headers.get(b"authorization", b"").removeprefix(b"Bearer ")
            if not hmac.compare_digest(sent, self.key):
                await JSONResponse({"detail": "invalid or missing API key"}, 401)(scope, receive, send)
                return
        await self.app(scope, receive, send)


def create_server(config: configuration.Config) -> MCPServer:
    sources = build_sources(config)
    signer = Signer(config.data_dir)
    names = ", ".join(sources) or "none configured"
    mcp = MCPServer(name="ebook-mcp", instructions=f"Search ebooks and get download links. Sources: {names}")

    def link(source: str, ref: str, book: Book, fmt: str) -> str:
        slug = re.sub(r"[^\w]+", "-", book.title).strip("-")[:60] or "book"
        return f"{config.public_url}/download/{signer.sign(source, ref)}/{quote(slug)}.{quote(fmt or 'bin')}"

    def describe(number: int, book: Book) -> str:
        facts = [book.authors, book.year, book.language, book.publisher, book.size]
        lines = [f"{number}. **{book.title}** [{book.source}]", "   " + " · ".join(f for f in facts if f)]
        lines += [f"   - {(f.format or 'file').upper()}: {link(book.source, f.ref, book, f.format)}" for f in book.files]
        if book.description:
            text = book.description
            lines.append("   - " + (text[:DESCRIPTION_LIMIT].rstrip() + "…" if len(text) > DESCRIPTION_LIMIT else text))
        return "\n".join(line for line in lines if line.strip())

    @mcp.tool()
    async def search_books(query: str, page: int = 1, source: str = "", file_format: str = "") -> str:
        """Search ebooks and get direct download links.

        Args:
            query: Title, author, ISBN or keyword
            page: Result page (default 1)
            source: Search only this source; empty searches all of them
            file_format: Only this format, e.g. "epub" or "pdf"

        Download a book by fetching its link with a plain HTTP GET. Fetching can use up a
        source's daily download quota, so only fetch the books the user actually wants.
        """
        query, source, file_format = query.strip(), source.strip(), file_format.strip().lower().lstrip(".")
        if not query:
            return "Error: query is required"
        if not sources:
            return "Error: no source is configured; set OPDS_SOURCES or ZLIB_EMAIL/ZLIB_PASSWORD"
        if source and source not in sources:
            return f"Error: unknown source '{source}'. Available: {names}"
        page = max(page, 1)
        chosen = [sources[source]] if source else list(sources.values())
        outcomes = await asyncio.gather(
            *(s.search(query, page, file_format) for s in chosen), return_exceptions=True
        )

        books: list[Book] = []
        notes: list[str] = []
        has_next = False
        for src, outcome in zip(chosen, outcomes):
            if isinstance(outcome, BaseException):
                logger.error("search on %s failed", src.name, exc_info=outcome)
                reason = str(outcome) if isinstance(outcome, SourceError) else type(outcome).__name__
                notes.append(f"> {src.name} failed: {reason}")
            else:
                books += outcome.books
                has_next = has_next or outcome.has_next

        if not books:
            return "\n".join([f"No results for '{query}' (page {page}).", *notes])
        lines = [f'**Search**: "{query}" — page {page}, {len(books)} results', *notes, ""]
        lines += [describe(i, b) + "\n" for i, b in enumerate(books, 1)]
        if has_next:
            lines.append(f"> More results: call again with page={page + 1}.")
        return "\n".join(lines)

    @mcp.custom_route("/health", methods=["GET"])
    async def health(request: Request) -> Response:
        return JSONResponse({"status": "ok", "sources": list(sources)})

    @mcp.custom_route("/download/{token}/{filename}", methods=["GET"])
    async def download(request: Request) -> Response:
        target = signer.verify(request.path_params["token"])
        if not target or target[0] not in sources:
            return PlainTextResponse("unknown download link", 404)
        if request.method == "HEAD":  # don't spend quota on a probe
            return Response()
        try:
            file = await sources[target[0]].download(target[1])
        except SourceError as e:
            return PlainTextResponse(str(e), 502)
        return StreamingResponse(
            file.chunks,
            media_type=file.media_type,
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(file.filename)}"},
        )

    return mcp


def create_app(config: configuration.Config):
    app = create_server(config).streamable_http_app(stateless_http=True, host=config.host)
    return ApiKey(app, config.api_key) if config.api_key else app


def main() -> None:
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    # httpx logs full URLs, which would put search queries in the log.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    config = configuration.load()
    uvicorn.run(create_app(config), host=config.host, port=config.port)


if __name__ == "__main__":
    main()
