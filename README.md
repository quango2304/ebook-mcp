# ebook-mcp

An MCP server (streamable HTTP) that searches several ebook sources at once and returns download links.

One tool: `search_books(query, page=1, source="", file_format="")`.

| Source | How |
|---|---|
| Z-Library | the [`zlib`](https://github.com/heartleo/zlib) CLI |
| Any OPDS catalog (1.x or 2.0) | HTTP, optional Basic auth |

Download links point back to this server (`/download/…`), which signs in to the source and streams
the file. Z-Library downloads count against your account's daily quota.

## Configure

```bash
cp .env.example .env
chmod 600 .env
```

Fill in `.env`; it is git-ignored. To add another OPDS catalog, add its name to `OPDS_SOURCES` and set
`OPDS_<NAME>_URL`, `OPDS_<NAME>_USERNAME`, `OPDS_<NAME>_PASSWORD`.

## Run locally

Needs Python 3.11+ and Go.

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
GOBIN="$PWD/bin" go install github.com/heartleo/zlib/cmd/zlib@v0.0.17
.venv/bin/python -m ebook_mcp
```

```bash
claude mcp add --transport http ebook http://127.0.0.1:8001/mcp
```

Tests (offline): `.venv/bin/python -m unittest discover -s tests`

## Deploy on a VPS

```bash
docker compose up -d --build
```

The port is published on `127.0.0.1` only, so an agent running directly on the host connects to
`http://127.0.0.1:8001/mcp`.

An agent in another container cannot reach that. For the telegram_agy bot, add this to `.env` and run
the same command; no port is published, and the bot uses `http://ebook-mcp:8001/mcp`:

```
COMPOSE_FILE=docker-compose.yml:docker-compose.agy.yml
```

`zlib` takes the password as a command-line argument when logging in, so other users on the same
machine could see it in the process list during that moment.

## Add a source

Implement `search` and `download` (see `ebook_mcp/sources/__init__.py`) and register it in `build_sources`.
