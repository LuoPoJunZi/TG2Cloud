"""Authenticated local handoff. Never send Telegram handles or credentials."""

import asyncio
import hmac
import http.client
import json
import secrets

from tg2cloud.domain.classification import safe_directory
from tg2cloud.transfer.ports import DestinationProbe


class Rejected(Exception):
    """A permanent refusal or an untrustworthy receipt."""


class Unavailable(Exception):
    """No definitive answer. Repeat the same receipt key."""


class Library:
    def __init__(self, port, secret):
        if (
            not 1 <= port <= 65535
            or len(secret) < 32
            or not all(33 <= ord(c) <= 126 for c in secret)
        ):
            raise ValueError("Media 端口或交接密钥无效")
        self.port = port
        self._key = secret
        self.lock = asyncio.Lock()
        self.origin = ""

    def request(self, item=None, *, sync=False, archive=False):
        conn = http.client.HTTPConnection(
            "127.0.0.1", self.port, timeout=180 if item and not (sync or archive) else 5
        )
        try:
            nonce = secrets.token_hex(32)
            path = "/internal/ingest" if item else "/internal/ready"
            if sync:
                path = "/internal/telegram"
            elif archive:
                path = "/internal/archive"
            body = json.dumps(item, ensure_ascii=False).encode() if item else b""
            signature = hmac.digest(
                self._key.encode(),
                f"request\n{nonce}\n{path}\n".encode() + body,
                "sha256",
            ).hex()
            headers = {"X-Media-Nonce": nonce, "X-Media-Signature": signature}
            if item:
                headers["Content-Type"] = "application/json"
                conn.request("POST", path, body, headers)
            else:
                conn.request("GET", path, headers=headers)
            response = conn.getresponse()
            if response.status in (400, 409, 413, 422):
                raise Rejected
            if response.status != 200:
                raise Unavailable
            limit = 16384 if sync else 4096
            payload = response.read(limit + 1)
            if len(payload) > limit:
                raise Rejected
            expected = hmac.digest(
                self._key.encode(),
                f"response\n{nonce}\n{path}\n".encode() + payload,
                "sha256",
            ).hex()
            supplied = response.getheader("X-Media-Signature", "")
            if not supplied.isascii() or not hmac.compare_digest(supplied, expected):
                raise Rejected
            return json.loads(payload)
        except (ValueError, OSError, http.client.HTTPException) as exc:
            raise Unavailable from exc
        finally:
            conn.close()

    async def probe(self):
        try:
            if await asyncio.to_thread(self.request) == {"ready": True}:
                return DestinationProbe(True, "media", "")
        except (Unavailable, Rejected):
            pass
        return DestinationProbe(
            False, "media", "媒体库不可用，请检查配对和服务", "network"
        )

    async def ensure_directory(self, relative_path):
        safe_directory(relative_path)

    async def ingest(self, item):
        receipt = await asyncio.to_thread(self.request, item)
        if receipt != {name: item[name] for name in ("key", "sha256", "size")}:
            raise Rejected
