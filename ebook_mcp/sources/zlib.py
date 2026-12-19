"""Z-Library, through the `zlib` CLI (https://github.com/heartleo/zlib)."""
from __future__ import annotations

import asyncio
import json
import mimetypes
import os
import shutil
import tempfile
from pathlib import Path

from ebook_mcp.config import ZlibConfig
from ebook_mcp.sources import Book, BookFile, Download, Page, SourceError, plain_text

EXIT_AUTH = 3
PAGE_SIZE = 20


class ZlibSource:
    name = "zlib"

    def __init__(self, config: ZlibConfig, data_dir: Path):
        self.config = config
        # A private HOME, so the CLI's session never touches the user's own ~/.config/zlib.
        self.home = data_dir / "zlib"
        self._login_lock = asyncio.Lock()
        self._logins = 0

    async def _exec(self, *args: str, timeout: float) -> tuple[int, str, str]:
        self.home.mkdir(parents=True, exist_ok=True, mode=0o700)
        env = {"HOME": str(self.home), "PATH": os.environ.get("PATH", "")}
        if self.config.proxy:
            env["ZLIB_PROXY"] = self.config.proxy
        try:
            proc = await asyncio.create_subprocess_exec(
                self.config.binary, *args, cwd=self.home, env=env,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
        except OSError as e:
            raise SourceError(f"cannot run the zlib binary: {e.strerror}") from e
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout)
        except TimeoutError:
            proc.kill()
            await proc.wait()
            raise SourceError(f"zlib {args[0]} timed out") from None
        return proc.returncode, out.decode(errors="replace"), err.decode(errors="replace")

    def _error(self, command: str, out: str, err: str) -> SourceError:
        lines = (err.strip() or out.strip()).splitlines()
        message = lines[-1] if lines else "no error message"
        return SourceError(f"zlib {command} failed: {message.replace(self.config.password, '***')[:300]}")

    async def _login(self, seen: int) -> None:
        async with self._login_lock:
            if self._logins != seen:  # someone else logged in while we waited
                return
            code, out, err = await self._exec(
                "login", "--email", self.config.email, "--password", self.config.password,
                "--domain", self.config.domain, timeout=90,
            )
            if code != 0:
                raise self._error("login", out, err)
            self._logins += 1

    async def _run(self, *args: str, timeout: float = 90) -> dict:
        """Run a --json command, logging in first if the session is missing or expired."""
        seen = self._logins
        code, out, err = await self._exec(*args, timeout=timeout)
        if code == EXIT_AUTH:
            await self._login(seen)
            code, out, err = await self._exec(*args, timeout=timeout)
        if code != 0:
            raise self._error(args[0], out, err)
        try:
            return json.loads(out)
        except ValueError:
            raise self._error(args[0], out, err) from None

    async def search(self, query: str, page: int, file_format: str) -> Page:
        args = ["search", "--json", "--page", str(page), "--count", str(PAGE_SIZE)]
        if file_format:
            args += ["--ext", file_format]
        data = await self._run(*args, "--", query)
        books = [
            Book(
                source=self.name,
                title=b.get("name") or "(untitled)",
                files=[BookFile((b.get("extension") or "").lower(), b["id"])],
                authors=", ".join(b.get("authors") or []),
                year="" if b.get("year") in (None, "0") else b["year"],
                language=b.get("language", ""),
                publisher=b.get("publisher", ""),
                size=b.get("size", ""),
                description=plain_text(b.get("description", "")),
            )
            for b in data.get("books") or []
            if ":" in b.get("id", "")
        ]
        return Page(books, has_next=page < data.get("total_pages", 0))

    async def download(self, ref: str) -> Download:
        directory = Path(tempfile.mkdtemp(prefix="ebook-"))
        try:
            data = await self._run(
                "download", "--json", "--no-embed", "--dir", str(directory), "--", ref, timeout=600
            )
            path = Path(data["path"])
            if not path.is_file():
                raise SourceError("zlib reported a download but the file is missing")
        except BaseException:
            shutil.rmtree(directory, ignore_errors=True)
            raise

        async def chunks():
            try:
                with path.open("rb") as f:
                    while chunk := f.read(65536):
                        yield chunk
            finally:
                shutil.rmtree(directory, ignore_errors=True)

        media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        return Download(path.name, media_type, chunks())
