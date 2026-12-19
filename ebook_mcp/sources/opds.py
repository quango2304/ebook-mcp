"""Any OPDS catalog, 1.x (Atom XML) or 2.0 (JSON), with optional HTTP Basic auth."""
from __future__ import annotations

import asyncio
import mimetypes
import re
import xml.etree.ElementTree as ET
from urllib.parse import quote, unquote, urljoin, urlsplit

import httpx

from ebook_mcp.config import OpdsConfig
from ebook_mcp.sources import Book, BookFile, Download, Page, SourceError, plain_text

ATOM = "{http://www.w3.org/2005/Atom}"
DC_TERMS = ("{http://purl.org/dc/terms/}", "{http://purl.org/dc/elements/1.1/}")
ACQUISITION = "http://opds-spec.org/acquisition"
NOT_FREE = ("/buy", "/borrow", "/subscribe", "/sample")
ACCEPT = "application/opds+json, application/atom+xml;q=0.9, application/xml;q=0.8, */*;q=0.5"
MAX_PAGE = 20  # page N is reached by following N-1 "next" links

FORMATS = {
    "application/epub+zip": "epub",
    "application/pdf": "pdf",
    "application/x-mobipocket-ebook": "mobi",
    "application/vnd.amazon.ebook": "azw3",
    "application/x-mobi8-ebook": "azw3",
    "application/x-fictionbook+xml": "fb2",
    "application/x-cbz": "cbz",
    "application/vnd.comicbook+zip": "cbz",
    "application/x-cbr": "cbr",
    "application/vnd.comicbook-rar": "cbr",
    "image/vnd.djvu": "djvu",
    "text/plain": "txt",
}


def file_format(media_type: str, href: str) -> str:
    media_type = media_type.split(";")[0].strip().lower()
    if media_type in FORMATS:
        return FORMATS[media_type]
    suffix = urlsplit(href).path.rsplit(".", 1)
    if len(suffix) == 2 and suffix[1].lower() in FORMATS.values():
        return suffix[1].lower()
    return media_type.rsplit("/", 1)[-1] or "file"


def expand_template(template: str, query: str) -> str:
    """Fill an OpenSearch ({searchTerms}) or URI-template ({?query}) search URL."""
    value = quote(query, safe="")

    def fill(match: re.Match) -> str:
        operator, names = match.group(1), [n.rstrip("?*") for n in match.group(2).split(",")]
        if operator:
            name = next((n for n in ("query", "q", "searchTerms") if n in names), None)
            return f"{operator}{name}={value}" if name else ""
        return value if names[0] in ("searchTerms", "query", "q") else ""

    return re.sub(r"\{([?&]?)([^}]+)\}", fill, template)


def _names(value) -> str:
    """OPDS 2.0 contributor: a string, an object with a name, or a list of those."""
    items = value if isinstance(value, list) else [value]
    names = []
    for item in items:
        name = item.get("name") if isinstance(item, dict) else item
        if isinstance(name, dict):
            name = next(iter(name.values()), "")
        if name:
            names.append(str(name))
    return ", ".join(names)


def _is_free_acquisition(rel) -> bool:
    rels = rel if isinstance(rel, list) else [rel or ""]
    return any(r.startswith(ACQUISITION) and not r.endswith(NOT_FREE) for r in rels)


class OpdsSource:
    def __init__(self, config: OpdsConfig):
        self.config = config
        self.name = config.name
        self._template = ""
        self._lock = asyncio.Lock()

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=60, follow_redirects=True, headers={"Accept": ACCEPT})

    def _auth(self, url: str):
        """Credentials go only to the catalog's own origin (httpx also drops them on redirects away)."""
        origin = lambda u: urlsplit(u)[:2]
        if self.config.username and origin(url) == origin(self.config.url):
            return (self.config.username, self.config.password)
        return None

    async def _get(self, client: httpx.AsyncClient, url: str) -> httpx.Response:
        try:
            response = await client.get(url, auth=self._auth(url))
        except httpx.HTTPError as e:
            raise SourceError(f"cannot reach the catalog ({type(e).__name__})") from e
        if response.status_code in (401, 403):
            raise SourceError("the catalog rejected the username or password")
        if response.status_code >= 400:
            raise SourceError(f"the catalog answered HTTP {response.status_code}")
        return response

    @staticmethod
    def _xml(response: httpx.Response) -> ET.Element:
        try:
            return ET.fromstring(response.content)
        except ET.ParseError as e:
            raise SourceError("the catalog sent invalid XML") from e

    async def _search_template(self, client: httpx.AsyncClient) -> str:
        async with self._lock:
            if self._template:
                return self._template
            response = await self._get(client, self.config.url)
            base = str(response.url)
            template = ""
            if "json" in response.headers.get("content-type", ""):
                for link in response.json().get("links", []):
                    if link.get("rel") == "search":
                        template = link.get("href", "")
                        break
            else:
                links = [link for link in self._xml(response).findall(f"{ATOM}link") if link.get("rel") == "search"]
                for link in sorted(links, key=lambda x: "{searchTerms}" not in x.get("href", "")):
                    href = link.get("href", "")
                    if "opensearchdescription" in link.get("type", ""):
                        description = await self._get(client, urljoin(base, href))
                        base = str(description.url)
                        urls = [u for u in self._xml(description).iter() if u.tag.endswith("}Url") or u.tag == "Url"]
                        urls.sort(key=lambda u: "atom" not in u.get("type", ""))
                        template = urls[0].get("template", "") if urls else ""
                    else:
                        template = href
                    if template:
                        break
            if not template:
                raise SourceError("the catalog does not advertise a search link")
            # urljoin would not touch the {placeholders}, so resolving here is safe.
            self._template = urljoin(base, template)
            return self._template

    async def search(self, query: str, page: int, file_format: str) -> Page:
        if page > MAX_PAGE:
            return Page([])
        async with self._client() as client:
            url = expand_template(await self._search_template(client), query)
            for number in range(1, page + 1):
                response = await self._get(client, url)
                base = str(response.url)
                if "json" in response.headers.get("content-type", ""):
                    books, next_href = self._parse_json(response.json(), base)
                else:
                    books, next_href = self._parse_atom(self._xml(response), base)
                if number == page:
                    break
                if not next_href:
                    return Page([])
                url = urljoin(base, next_href)
        if file_format:
            for book in books:
                book.files = [f for f in book.files if f.format == file_format]
        return Page([b for b in books if b.files], has_next=bool(next_href) and page < MAX_PAGE)

    def _parse_atom(self, root: ET.Element, base: str) -> tuple[list[Book], str]:
        def term(entry: ET.Element, name: str) -> str:
            for ns in DC_TERMS:
                if text := (entry.findtext(f"{ns}{name}") or "").strip():
                    return text
            return ""

        books = []
        for entry in root.findall(f"{ATOM}entry"):
            files = [
                BookFile(file_format(link.get("type", ""), link.get("href", "")), urljoin(base, link.get("href", "")))
                for link in entry.findall(f"{ATOM}link")
                if _is_free_acquisition(link.get("rel")) and link.get("href")
            ]
            if not files:
                continue
            summary = entry.find(f"{ATOM}summary")
            if summary is None:
                summary = entry.find(f"{ATOM}content")
            books.append(Book(
                source=self.name,
                title=(entry.findtext(f"{ATOM}title") or "(untitled)").strip(),
                files=files,
                authors=", ".join(a.findtext(f"{ATOM}name", "").strip() for a in entry.findall(f"{ATOM}author")),
                year=term(entry, "issued")[:4],
                language=term(entry, "language"),
                publisher=term(entry, "publisher"),
                description=plain_text("".join(summary.itertext())) if summary is not None else "",
            ))
        next_href = next(
            (link.get("href", "") for link in root.findall(f"{ATOM}link") if link.get("rel") == "next"), ""
        )
        return books, next_href

    def _parse_json(self, feed: dict, base: str) -> tuple[list[Book], str]:
        publications = list(feed.get("publications", []))
        for group in feed.get("groups", []):
            publications += group.get("publications", [])
        books = []
        for publication in publications:
            meta = publication.get("metadata", {})
            files = [
                BookFile(file_format(link.get("type", ""), link["href"]), urljoin(base, link["href"]))
                for link in publication.get("links", [])
                if _is_free_acquisition(link.get("rel")) and link.get("href")
            ]
            if not files:
                continue
            books.append(Book(
                source=self.name,
                title=_names(meta.get("title")) or "(untitled)",
                files=files,
                authors=_names(meta.get("author")),
                year=str(meta.get("published", ""))[:4],
                language=_names(meta.get("language")),
                publisher=_names(meta.get("publisher")),
                description=plain_text(meta.get("description", "")),
            ))
        next_href = next((link.get("href", "") for link in feed.get("links", []) if link.get("rel") == "next"), "")
        return books, next_href

    async def download(self, ref: str) -> Download:
        client = self._client()
        try:
            request = client.build_request("GET", ref, headers={"Accept": "*/*"})
            response = await client.send(request, auth=self._auth(ref), stream=True)
        except httpx.HTTPError as e:
            await client.aclose()
            raise SourceError(f"cannot reach the catalog ({type(e).__name__})") from e
        if response.status_code != 200:
            await client.aclose()
            raise SourceError(f"the catalog answered HTTP {response.status_code}")

        async def chunks():
            try:
                async for chunk in response.aiter_bytes():
                    yield chunk
            finally:
                await response.aclose()
                await client.aclose()

        media_type = response.headers.get("content-type", "application/octet-stream")
        disposition = response.headers.get("content-disposition", "")
        if found := re.search(r"filename\*=UTF-8''([^;]+)", disposition, re.I):
            filename = unquote(found.group(1))
        elif found := re.search(r'filename="?([^";]+)', disposition):
            filename = found.group(1)
        else:
            filename = unquote(urlsplit(str(response.url)).path.rsplit("/", 1)[-1])
            if "." not in filename:
                filename += mimetypes.guess_extension(media_type.split(";")[0]) or ""
        return Download(filename, media_type, chunks())
