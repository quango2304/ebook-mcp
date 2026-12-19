"""Configuration from environment variables, falling back to ./.env (see .env.example)."""
from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class OpdsConfig:
    name: str
    url: str
    username: str = ""
    password: str = ""


@dataclass(frozen=True)
class ZlibConfig:
    email: str
    password: str
    domain: str
    binary: str
    proxy: str = ""


@dataclass(frozen=True)
class Config:
    host: str
    port: int
    public_url: str
    api_key: str
    data_dir: Path
    zlib: ZlibConfig | None
    opds: tuple[OpdsConfig, ...]


def read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if path.exists():
        for line in path.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                value = value[1:-1]
            values[key.strip()] = value
    return values


def load(env: dict[str, str] | None = None) -> Config:
    if env is None:
        env = {**read_env_file(ROOT / ".env"), **os.environ}

    def get(name: str, default: str = "") -> str:
        return env.get(name, "").strip() or default

    host = get("MCP_HOST", "127.0.0.1")
    port = int(get("MCP_PORT", "8001"))

    zlib = None
    if get("ZLIB_EMAIL") and get("ZLIB_PASSWORD"):
        local = ROOT / "bin" / "zlib"
        zlib = ZlibConfig(
            email=get("ZLIB_EMAIL"),
            password=get("ZLIB_PASSWORD"),
            domain=get("ZLIB_DOMAIN", "https://z-lib.gd"),
            binary=get("ZLIB_BIN") or (str(local) if local.exists() else shutil.which("zlib") or "zlib"),
            proxy=get("ZLIB_PROXY"),
        )

    opds = []
    for name in filter(None, (n.strip() for n in get("OPDS_SOURCES").split(","))):
        prefix = "OPDS_" + re.sub(r"\W", "_", name).upper()
        if not get(f"{prefix}_URL"):
            raise RuntimeError(f"OPDS_SOURCES lists '{name}' but {prefix}_URL is not set")
        opds.append(OpdsConfig(name, get(f"{prefix}_URL"), get(f"{prefix}_USERNAME"), get(f"{prefix}_PASSWORD")))

    return Config(
        host=host,
        port=port,
        public_url=get("PUBLIC_URL", f"http://127.0.0.1:{port}").rstrip("/"),
        api_key=get("MCP_API_KEY"),
        data_dir=Path(get("DATA_DIR", str(ROOT / "data"))),
        zlib=zlib,
        opds=tuple(opds),
    )
