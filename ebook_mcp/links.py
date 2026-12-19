"""Signed download tokens: a link can only fetch what a search actually returned."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
from pathlib import Path


class Signer:
    def __init__(self, data_dir: Path):
        data_dir.mkdir(parents=True, exist_ok=True)
        path = data_dir / "secret"
        if not path.exists():
            path.touch(mode=0o600)
            path.write_bytes(secrets.token_bytes(32))
        self._key = path.read_bytes()

    def _mac(self, payload: str) -> str:
        return hmac.new(self._key, payload.encode(), hashlib.sha256).hexdigest()[:32]

    def sign(self, source: str, ref: str) -> str:
        payload = base64.urlsafe_b64encode(json.dumps([source, ref]).encode()).decode().rstrip("=")
        return f"{payload}.{self._mac(payload)}"

    def verify(self, token: str) -> tuple[str, str] | None:
        payload, _, mac = token.partition(".")
        if not hmac.compare_digest(mac.encode(), self._mac(payload).encode()):
            return None
        source, ref = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        return source, ref
