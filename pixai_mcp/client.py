"""PixAI v2 HTTP boundary. Never expose raw transport exceptions to MCP clients."""

import asyncio
import json
import os
import re
import time
from typing import Any

import httpx

API = "https://api.pixai.art/v2"
MAX_IMAGE = 32 * 1024 * 1024
POLL_SECONDS = 1.5
ID_PATTERN = r"^[0-9]{1,64}$"


class PixAIError(Exception):
    """Only safe, user-facing messages belong here."""


def checked_id(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(ID_PATTERN, value):
        raise PixAIError("Expected a decimal PixAI ID as a string.")
    return value


def _key() -> str:
    key = os.environ.get("PIXAI_API_KEY", "").strip()
    if key and (not key.isascii() or not key.isprintable() or " " in key):
        raise PixAIError("Invalid PIXAI_API_KEY format.")
    return key


def media_url(value: object) -> str:
    # Accepted only from PixAI responses. Never accept a tool-provided URL.
    try:
        url = httpx.URL(value) if isinstance(value, str) else None
        if url and url.scheme == "https" and url.host and not url.userinfo:
            return str(url)
    except (ValueError, httpx.InvalidURL):
        pass
    raise PixAIError("Invalid media URL from PixAI.")


class PixAI:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None):
        self.transport = transport
        self._poll_lock = asyncio.Lock()
        self._next_poll = 0.0

    async def _send(self, method: str, url: str, *, limit: int, **kwargs) -> bytes:
        # httpx defaults to zero connection retries. No retry loops or redirects.
        try:
            async with (
                httpx.AsyncClient(
                    transport=self.transport,
                    follow_redirects=False,
                    timeout=httpx.Timeout(60, connect=10),
                ) as client,
                client.stream(method, url, **kwargs) as response,
            ):
                if not response.is_success:
                    raise PixAIError(
                        f"HTTP {response.status_code}. Request stopped. Do not automatically retry."
                    )
                content = bytearray()
                async for chunk in response.aiter_bytes(65536):
                    if len(content) + len(chunk) > limit:
                        raise PixAIError("Response too large.")
                    content.extend(chunk)
                return bytes(content)
        except PixAIError:
            raise
        except (httpx.HTTPError, httpx.InvalidURL, OSError, ValueError, ImportError):
            # Exceptions can include headers, a signed URL or the raw response.
            raise PixAIError(
                "Network error. Outcome unknown. Do not automatically retry."
            ) from None

    async def api(
        self, method: str, path: str, *, optional_auth=False, **kwargs
    ) -> Any:
        key = _key()
        if not key and not optional_auth:
            raise PixAIError("Set PIXAI_API_KEY in the server environment.")
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        raw = await self._send(
            method, API + path, limit=8 * 1024 * 1024, headers=headers, **kwargs
        )
        try:
            result = json.loads(raw)
            if key and key in json.dumps(result, ensure_ascii=False):
                raise PixAIError("Unsafe response suppressed.")
            return result
        except (ValueError, RecursionError):
            raise PixAIError("Invalid PixAI JSON response.") from None

    async def upload(self, data: bytes, mime: str) -> str:
        target = await self.api(
            "POST", "/media/image/upload-url", json={"isEphemeral": True}
        )
        external_id = target["externalId"]
        if not isinstance(external_id, str) or not external_id:
            raise PixAIError("Missing upload identifier.")
        await self._send(
            "PUT",
            media_url(target["uploadUrl"]),
            limit=1024 * 1024,
            content=data,
            headers={"Content-Type": mime},
        )
        item = await self.api(
            "POST",
            "/media/image/register",
            json={"externalId": external_id, "isEphemeral": True},
        )
        return checked_id(item["id"])

    async def download(self, media_id: str) -> bytes:
        items = await self.api(
            "GET",
            "/media/batch",
            optional_auth=True,
            params={"ids": checked_id(media_id)},
        )
        for item in items:
            if item["id"] == media_id and item["type"] == "IMAGE":
                for variant in item.get("urls") or []:
                    if variant.get("variant") == "PUBLIC" and variant.get("url"):
                        return await self._send(
                            "GET", media_url(variant["url"]), limit=MAX_IMAGE
                        )
        raise PixAIError("Full image unavailable for this media ID.")

    async def generate(self, payload: dict) -> dict:
        result = await self.api("POST", "/image/create", json=payload)
        self._next_poll = time.monotonic() + POLL_SECONDS
        return task_summary(result)

    async def task(self, task_id: str, max_checks: int) -> dict:
        task_id = checked_id(task_id)
        for _ in range(max_checks):
            # Share the gate with concurrent tool calls, including one-shot checks.
            async with self._poll_lock:
                while (delay := self._next_poll - time.monotonic()) > 0:
                    await asyncio.sleep(delay)
                try:
                    data = await self.api("GET", f"/task/{task_id}")
                finally:
                    self._next_poll = time.monotonic() + POLL_SECONDS
            result = task_summary(data)
            if result["task_id"] != task_id:
                raise PixAIError("Mismatched task ID.")
            if result["status"] not in ("waiting", "running"):
                break
        return result


def task_summary(data: dict) -> dict:
    status = data["status"]
    if status not in ("waiting", "running", "completed", "failed", "cancelled"):
        raise PixAIError("Unrecognized task status. Polling stopped.")
    outputs = data.get("outputs") or {}
    # Return stable IDs rather than expiring signed URLs or arbitrary messages.
    return {
        "task_id": checked_id(data["id"]),
        "status": status,
        "media_ids": [checked_id(item) for item in outputs.get("mediaIds", [])],
        "seed": outputs.get("seed"),
        "paid_quota": data.get("paidQuota"),
        "failure_code": (data.get("taskStatusMsgI18n") or {}).get("key"),
    }
