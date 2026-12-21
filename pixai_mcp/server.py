"""Run locally over stdio with python -m pixai_mcp."""

import asyncio
import logging
from contextlib import contextmanager
from typing import Annotated, Any, Literal

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from .client import ID_PATTERN, PixAI, PixAIError, checked_id
from .images import read_reference, save_download

# Recommended models and contextImages support in https://platform.pixai.art/llms-full.txt
TSUBAKI_35 = "2084181602237314823"
TSUBAKI_35_FLASH = "2088487252071792482"
TSUBAKI_3 = "2024383379556065549"
TSUBAKI_3_FLASH = "2050048243034896798"
TSUBAKI_2 = "1983308862240288769"
RECOMMENDED = {
    TSUBAKI_35: "Tsubaki 3.5",
    TSUBAKI_35_FLASH: "Tsubaki 3.5 Flash",
    TSUBAKI_3: "Tsubaki.3",
    TSUBAKI_3_FLASH: "Tsubaki.3 Flash",
    TSUBAKI_2: "Tsubaki.2",
    "1861558740588989558": "Haruka v2",
    "1954632828118619567": "Hoshino v2",
}
FLASH = {TSUBAKI_35_FLASH, TSUBAKI_3_FLASH}
REFERENCE_MODELS = {TSUBAKI_35, TSUBAKI_3} | FLASH
PixID = Annotated[str, Field(pattern=ID_PATTERN)]
Ratio = Literal[
    "1:1", "2:3", "3:2", "3:4", "4:3", "3:5", "5:3", "9:16", "16:9", "1:3", "3:1"
]

mcp = FastMCP(
    "PixAI",
    log_level="WARNING",
    instructions="Generate only when requested. Generation consumes credits. "
    "Never retry failures automatically. Never ask for API keys as tool arguments.",
)
api = PixAI()
READ = ToolAnnotations(readOnlyHint=True)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False)


@contextmanager
def tool_errors():
    try:
        yield
    except PixAIError as error:
        raise ToolError(str(error)) from None
    except OSError:
        raise ToolError(
            "Cannot access local image. Check file and folder permissions."
        ) from None
    except Exception:  # noqa: BLE001 - mask unexpected errors at the MCP boundary
        raise ToolError(
            "Unexpected response or local error. Do not automatically retry."
        ) from None


@mcp.tool(annotations=READ)
async def list_models(
    keyword: Annotated[str, Field(min_length=1, max_length=256)] | None = None,
    size: Annotated[int, Field(ge=2, le=50)] = 24,
    offset: Annotated[int, Field(ge=0, le=10000)] = 0,
    recommended_only: bool = False,
) -> dict[str, Any]:
    """Search PixAI base models. Use model_version_id for generation. recommended_only uses offline docs."""
    with tool_errors():
        if recommended_only:
            matches = [
                {
                    "title": title,
                    "model_version_id": version,
                    "supports_references": version in REFERENCE_MODELS,
                }
                for version, title in RECOMMENDED.items()
                if not keyword or keyword.casefold() in title.casefold()
            ]
            return {
                "models": matches[offset : offset + size],
                "has_more": len(matches) > offset + size,
            }
        params = {"usageType": "MODEL", "size": size, "offset": offset}
        if keyword:
            params["keyword"] = keyword
        page = await api.api(
            "GET", "/generation-model/search", optional_auth=True, params=params
        )
        models = []
        for item in page["data"]:
            version = item.get("latestAvailableVersionId")
            models.append(
                {
                    "title": item["title"],
                    "type": item["type"],
                    "model_version_id": checked_id(version) if version else None,
                    "supports_references": version in REFERENCE_MODELS,
                }
            )
        return {"models": models, "has_more": page["hasMore"]}


@mcp.tool(annotations=WRITE)
async def upload_reference(filename: str) -> dict[str, Any]:
    """Upload a named PNG/JPEG/WebP in the references folder as a private, temporary PixAI input."""
    with tool_errors():
        data, mime = await asyncio.to_thread(read_reference, filename)
        return {"media_id": await api.upload(data, mime)}


@mcp.tool(annotations=WRITE)
async def generate_image(
    prompt: Annotated[str, Field(min_length=1, max_length=10000)],
    model_version_id: PixID = TSUBAKI_3,
    aspect_ratio: Ratio = "1:1",
    size: Literal["1k", "1.5k"] = "1k",
    reference_media_ids: Annotated[list[PixID], Field(max_length=3)] | None = None,
    negative_prompt: Annotated[str, Field(max_length=4096)] | None = None,
    seed: int | None = None,
    batch_size: Literal[1, 4] = 1,
) -> dict[str, Any]:
    """Submit one paid task. Default Tsubaki.3. Up to 3 references on Tsubaki.3/3.5 incl. Flash.
    Omit negative_prompt with references or Flash. Never resubmit automatically, even on timeout.
    """
    with tool_errors():
        if not prompt.strip():
            raise PixAIError("A nonblank prompt is required.")
        if (
            model_version_id not in REFERENCE_MODELS | {TSUBAKI_2}
            and len(prompt) > 4096
        ):
            raise PixAIError("This model allows at most 4096 prompt characters.")
        payload = {
            "modelVersionId": model_version_id,
            "prompt": prompt,
            "aspectRatio": aspect_ratio,
            "size": size,
            "batchSize": batch_size,
        }
        if reference_media_ids:
            if model_version_id not in REFERENCE_MODELS:
                raise PixAIError("Use a Tsubaki.3 or 3.5 model for references.")
            payload["contextImages"] = reference_media_ids
        if negative_prompt:
            if reference_media_ids or model_version_id in FLASH:
                raise PixAIError(
                    "Omit negative_prompt with references or Flash models."
                )
            payload["negativePrompt"] = negative_prompt
        if seed is not None:
            payload["seed"] = seed
        return await api.generate(payload)


@mcp.tool(annotations=READ)
async def get_task(
    task_id: PixID, max_checks: Annotated[int, Field(ge=1, le=40)] = 1
) -> dict[str, Any]:
    """Check a task once or poll while waiting/running. Checks are spaced at least 1.5s apart.
    Stop on any error or terminal status. Download each finished media_id with download_image.
    """
    with tool_errors():
        return await api.task(task_id, max_checks)


@mcp.tool(annotations=WRITE)
async def download_image(media_id: PixID) -> dict[str, Any]:
    """Download one PixAI media ID to a unique local file in the downloads folder and return its path."""
    with tool_errors():
        data = await api.download(media_id)
        return await asyncio.to_thread(save_download, data, media_id)


def main():
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    mcp.run(transport="stdio")
