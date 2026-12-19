"""No network or accounts needed: a fake OPDS server and a fake `zlib` binary.

    python -m unittest discover -s tests
"""
import asyncio
import base64
import json
import re
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from mcp.client import Client
from starlette.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ebook_mcp import config as configuration  # noqa: E402
from ebook_mcp.server import create_app, create_server  # noqa: E402
from ebook_mcp.sources.opds import expand_template  # noqa: E402

AUTH = "Basic " + base64.b64encode(b"reader:s3cret!!!").decode()
ACQ = "http://opds-spec.org/acquisition"

PAGES = {
    "/v1": ("application/atom+xml", """<feed xmlns="http://www.w3.org/2005/Atom">
        <link rel="search" type="application/opensearchdescription+xml" href="/v1/osd"/></feed>"""),
    "/v1/osd": ("application/opensearchdescription+xml", """<OpenSearchDescription xmlns="http://a9.com/-/spec/opensearch/1.1/">
        <Url type="application/atom+xml" template="/v1/search?q={searchTerms}&amp;p={startPage?}"/></OpenSearchDescription>"""),
    "/v1/search?q=dune&p=": ("application/atom+xml", f"""<feed xmlns="http://www.w3.org/2005/Atom" xmlns:dc="http://purl.org/dc/terms/">
        <link rel="next" href="/v1/more"/>
        <entry><title>Dune</title><author><name>Frank Herbert</name></author><dc:language>en</dc:language>
          <link rel="{ACQ}" type="application/epub+zip" href="/file/dune.epub"/>
          <link rel="{ACQ}" type="application/pdf" href="/file/dune.pdf"/></entry>
        <entry><title>Folder</title><link rel="subsection" href="/x"/></entry></feed>"""),
    "/v1/more": ("application/atom+xml", f"""<feed xmlns="http://www.w3.org/2005/Atom">
        <entry><title>Dune Messiah</title><link rel="{ACQ}/open-access" type="application/epub+zip" href="/file/dune.epub"/></entry></feed>"""),
    "/v2": ("application/opds+json", json.dumps({"links": [{"rel": "search", "href": "/v2/search{?query}", "templated": True}]})),
    "/v2/search?query=dune": ("application/opds+json", json.dumps({"publications": [{
        "metadata": {"title": "Dune (v2)", "author": [{"name": "Frank Herbert"}], "published": "1965-08-01"},
        "links": [{"rel": ACQ, "type": "application/epub+zip", "href": "/file/dune.epub"}]}]})),
    "/file/dune.epub": ("application/epub+zip", "EPUB-BYTES"),
}

FAKE_ZLIB = f"""#!{sys.executable}
import json, os, sys
args = sys.argv[1:]
session = os.path.join(os.environ["HOME"], "session")
if args[0] == "login":
    open(session, "w").close()
    sys.exit(0)
if not os.path.exists(session):
    sys.exit(3)
if args[0] == "search":
    print(json.dumps({{"total_pages": 2, "books": [{{"id": "1:abc", "name": "Dune (z)", "authors": ["F. Herbert"],
                                                    "extension": "epub", "year": "0",
                                                    "description": "<p>Spice&nbsp;&amp; sand</p>"}}]}}))
else:
    path = os.path.join(args[args.index("--dir") + 1], "Dune.epub")
    with open(path, "w") as f:
        f.write("ZLIB-BYTES")
    print(json.dumps({{"path": path}}))
"""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.headers.get("Authorization") != AUTH:
            self.send_response(401)
            self.end_headers()
            return
        if self.path not in PAGES:
            self.send_response(404)
            self.end_headers()
            return
        kind, body = PAGES[self.path]
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body.encode())))
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, *args):
        pass


class ServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.opds = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.opds.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.opds.shutdown()
        cls.opds.server_close()

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        tmp = Path(directory.name)
        fake = tmp / "zlib"
        fake.write_text(FAKE_ZLIB)
        fake.chmod(0o755)
        base = f"http://127.0.0.1:{self.opds.server_port}"
        self.env = {
            "DATA_DIR": str(tmp / "data"), "PUBLIC_URL": "http://127.0.0.1:8001",
            "ZLIB_EMAIL": "a@b.c", "ZLIB_PASSWORD": "pw", "ZLIB_BIN": str(fake),
            "OPDS_SOURCES": "one,two",
            "OPDS_ONE_URL": f"{base}/v1", "OPDS_ONE_USERNAME": "reader", "OPDS_ONE_PASSWORD": "s3cret!!!",
            "OPDS_TWO_URL": f"{base}/v2", "OPDS_TWO_USERNAME": "reader", "OPDS_TWO_PASSWORD": "s3cret!!!",
        }
        self.config = configuration.load(self.env)

    def search(self, config=None, **arguments):
        async def run():
            async with Client(create_server(config or self.config)) as client:
                result = await client.call_tool("search_books", {"query": "dune", **arguments})
                return result.content[0].text

        return asyncio.run(run())

    def fetch(self, *links):
        with TestClient(create_app(self.config), base_url="http://127.0.0.1:8001") as client:
            return [client.get(link) for link in links]

    def test_merges_all_sources(self):
        text = self.search()
        for title in ("Dune** [one]", "Dune (v2)** [two]", "Dune (z)** [zlib]"):
            self.assertIn(title, text)
        self.assertNotIn("Folder", text)
        self.assertIn("Spice & sand", text)
        self.assertIn("page=2", text)
        self.assertNotIn("s3cret", text)

    def test_links_download_from_every_source(self):
        links = re.findall(r"EPUB: (\S+)", self.search())
        bodies = [r.content for r in self.fetch(*links)]
        self.assertEqual(bodies, [b"EPUB-BYTES", b"EPUB-BYTES", b"ZLIB-BYTES"])

    def test_tampered_link_is_rejected(self):
        link = re.search(r"EPUB: (\S+)", self.search()).group(1)
        token = link.split("/")[-2]
        response, = self.fetch(link.replace(token, token[:-1] + ("0" if token[-1] != "0" else "1")))
        self.assertEqual(response.status_code, 404)

    def test_filters_and_paging(self):
        text = self.search(source="one", file_format="pdf")
        self.assertIn("PDF:", text)
        self.assertNotIn("EPUB:", text)
        self.assertIn("Dune Messiah", self.search(source="one", page=2))

    def test_one_source_failing_keeps_the_rest(self):
        config = configuration.load({**self.env, "OPDS_ONE_PASSWORD": "wrong"})
        text = self.search(config)
        self.assertIn("one failed: the catalog rejected", text)
        self.assertIn("Dune (v2)", text)

    def test_api_key(self):
        config = configuration.load({**self.env, "MCP_API_KEY": "k"})
        with TestClient(create_app(config), base_url="http://127.0.0.1:8001") as client:
            self.assertEqual(client.post("/mcp", json={}).status_code, 401)
            self.assertEqual(client.get("/health").status_code, 200)

    def test_template(self):
        self.assertEqual(expand_template("/s{?query,title}", "a b"), "/s?query=a%20b")
        self.assertEqual(expand_template("/s?q={searchTerms}&n={count?}", "a&b"), "/s?q=a%26b&n=")


if __name__ == "__main__":
    unittest.main()
