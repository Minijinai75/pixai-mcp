import asyncio
import io
import itertools
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.server.fastmcp.exceptions import ToolError
from PIL import Image

from pixai_mcp import server
from pixai_mcp.client import PixAI

FAKE = "mock-secret-for-tests-only"


def png(width=3):
    buf = io.BytesIO()
    Image.new("RGB", (width, 4)).save(buf, "PNG")
    return buf.getvalue()


class Tools(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = patch.dict(
            os.environ,
            PIXAI_API_KEY=FAKE,
            PIXAI_REFERENCES_DIR=tmp.name,
            PIXAI_DOWNLOADS_DIR=tmp.name,
        )
        env.start()
        self.addCleanup(env.stop)
        self.requests = []
        self.responses = []

        def handle(request):
            self.requests.append(request)
            response = self.responses.pop(0)
            if isinstance(response, Exception):
                raise response
            return response

        mock = patch.object(server, "api", PixAI(httpx.MockTransport(handle)))
        mock.start()
        self.addCleanup(mock.stop)

    def respond(self, *items):
        self.responses.extend(httpx.Response(200, json=item) for item in items)

    async def test_models(self):
        self.respond(
            {
                "data": [
                    {
                        "id": "123",
                        "title": "Test",
                        "type": "SDXL_MODEL",
                        "latestAvailableVersionId": "456",
                    }
                ],
                "hasMore": False,
            }
        )
        page = await server.list_models("Test", 5, 2)
        self.assertEqual(page["models"][0]["model_version_id"], "456")
        req = self.requests[0]
        self.assertEqual(req.url.path, "/v2/generation-model/search")
        self.assertEqual(
            dict(req.url.params),
            {"usageType": "MODEL", "size": "5", "offset": "2", "keyword": "Test"},
        )

    async def test_anon_and_missing_key(self):
        del os.environ["PIXAI_API_KEY"]
        self.respond({"data": [], "hasMore": False})
        await server.list_models()
        self.assertNotIn("authorization", self.requests[0].headers)
        with self.assertRaisesRegex(ToolError, "PIXAI_API_KEY"):
            await server.generate_image("test")
        self.assertEqual(len(self.requests), 1)

    async def test_upload_then_generate(self):
        image = png()
        (self.root / "ref.png").write_bytes(image)
        self.respond(
            {
                "uploadUrl": "https://storage.example/path?signature=private",
                "externalId": "upload-token",
            }
        )
        self.responses.append(httpx.Response(204))
        self.respond({"id": "987"}, {"id": "321", "status": "waiting"})
        ref = await server.upload_reference("ref.png")
        result = await server.generate_image(
            "cat", reference_media_ids=[ref["media_id"]], seed=0
        )
        self.assertEqual(result["task_id"], "321")
        start, put, register, generate = self.requests
        self.assertEqual(start.url.path, "/v2/media/image/upload-url")
        self.assertEqual(json.loads(start.content), {"isEphemeral": True})
        self.assertEqual(put.method, "PUT")
        self.assertEqual(put.content, image)
        self.assertEqual(put.headers["content-type"], "image/png")
        self.assertNotIn("authorization", put.headers)
        self.assertEqual(register.url.path, "/v2/media/image/register")
        self.assertEqual(
            json.loads(register.content),
            {"externalId": "upload-token", "isEphemeral": True},
        )
        for req in (start, register, generate):
            self.assertEqual(req.headers["authorization"], "Bearer " + FAKE)
            self.assertEqual(req.url.host, "api.pixai.art")
            self.assertEqual(req.method, "POST")
        self.assertEqual(generate.url.path, "/v2/image/create")
        self.assertEqual(
            json.loads(generate.content),
            {
                "prompt": "cat",
                "modelVersionId": "2024383379556065549",
                "seed": 0,
                "contextImages": ["987"],
                "batchSize": 1,
                "aspectRatio": "1:1",
                "size": "1k",
            },
        )

    async def test_failed_put_stops_before_register(self):
        (self.root / "ref.png").write_bytes(png())
        self.respond(
            {"uploadUrl": "https://storage.example/test", "externalId": "token"}
        )
        self.responses.append(httpx.Response(503))
        with self.assertRaisesRegex(ToolError, "503"):
            await server.upload_reference("ref.png")
        self.assertEqual(len(self.requests), 2)

    async def test_validation_before_sending(self):
        (self.root / "big.png").write_bytes(png(4000))
        (self.root / "fake.jpg").write_text("hello")
        for name in ("../secret", "/tmp/file", "big.png", "fake.jpg"):
            with self.assertRaises(ToolError):
                await server.upload_reference(name)
        for options in (
            {"reference_media_ids": ["1"], "negative_prompt": "blur"},
            {"reference_media_ids": ["1"], "model_version_id": server.TSUBAKI_2},
            {"negative_prompt": "x", "model_version_id": server.TSUBAKI_35_FLASH},
        ):
            with self.assertRaises(ToolError):
                await server.generate_image("cat", **options)
        self.assertFalse(self.requests)

    async def test_no_retry_redirect_or_leak(self):
        for code in (302, 401, 429, 500):
            self.responses.append(
                httpx.Response(
                    code, text=FAKE, headers={"Location": "https://elsewhere.example"}
                )
            )
            with self.assertRaises(ToolError) as exc:
                await server.generate_image("cat")
            self.assertIn(str(code), str(exc.exception))
            self.assertNotIn(FAKE, str(exc.exception))
        self.responses.append(httpx.ReadTimeout(FAKE))
        with self.assertRaises(ToolError) as exc:
            await server.generate_image("cat")
        self.assertNotIn(FAKE, str(exc.exception))
        self.assertEqual(len(self.requests), 5)

    async def test_no_echo_in_success(self):
        self.respond(
            {"id": "321", "status": "failed", "taskStatusMsgI18n": {"key": FAKE}}
        )
        with self.assertRaises(ToolError) as exc:
            await server.generate_image("cat")
        self.assertNotIn(FAKE, str(exc.exception))

    async def test_404_stops_polling(self):
        self.responses.append(httpx.Response(404))
        with self.assertRaisesRegex(ToolError, "404"):
            await server.get_task("234", max_checks=5)
        self.assertEqual(len(self.requests), 1)

    async def test_terminal_states(self):
        for status in ("failed", "cancelled", "completed"):
            self.respond(
                {"id": "23", "status": status, "outputs": {"mediaIds": ["998"]}}
            )
            result = await server.get_task("23", 10)
            self.assertEqual(result["status"], status)
            self.assertEqual(result["media_ids"], ["998"])
        self.assertEqual(len(self.requests), 3)

    async def test_poll_interval_including_concurrent_calls(self):
        times = []
        states = iter(["waiting", "running", "completed", "completed"])

        def handler(req):
            times.append(time.monotonic())
            return httpx.Response(200, json={"id": "235", "status": next(states)})

        client = PixAI(httpx.MockTransport(handler))
        await client.generate({})
        results = await asyncio.gather(client.task("235", 3), client.task("235", 3))
        self.assertEqual([item["status"] for item in results], ["completed"] * 2)
        self.assertEqual(len(times), 4)
        for a, b in itertools.pairwise(times):
            self.assertGreaterEqual(b - a, 1.5)

    async def test_download(self):
        data = png()
        for _ in range(2):
            self.respond(
                [
                    {"type": "IMAGE", "id": "20", "urls": []},
                    {
                        "type": "IMAGE",
                        "id": "21",
                        "urls": [
                            {
                                "variant": "THUMBNAIL",
                                "url": "https://cdn.example/small",
                            },
                            {
                                "variant": "PUBLIC",
                                "url": "https://cdn.example/original",
                            },
                        ],
                    },
                ]
            )
            self.responses.append(httpx.Response(200, content=data))
            saved = await server.download_image("21")
            self.assertEqual(Path(saved["path"]).read_bytes(), data)
        self.assertEqual(len(list(self.root.glob("*.png"))), 2)
        self.assertEqual(self.requests[0].url.path, "/v2/media/batch")
        self.assertEqual(self.requests[0].url.params["ids"], "21")
        self.assertEqual(str(self.requests[1].url), "https://cdn.example/original")
        self.assertNotIn("authorization", self.requests[1].headers)

    async def test_reject_bad_download(self):
        self.respond(
            [
                {
                    "type": "IMAGE",
                    "id": "21",
                    "urls": [
                        {"variant": "PUBLIC", "url": "https://cdn.example/notanimage"}
                    ],
                }
            ]
        )
        self.responses.append(httpx.Response(200, text="<html>"))
        with self.assertRaises(ToolError):
            await server.download_image("21")
        self.assertFalse(list(self.root.iterdir()))


class Protocol(unittest.IsolatedAsyncioTestCase):
    async def test_stdio(self):
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "pixai_mcp"],
            env={"PIXAI_API_KEY": FAKE},
        )
        with tempfile.TemporaryFile(mode="w+") as err:
            async with (
                stdio_client(params, errlog=err) as (read, write),
                ClientSession(read, write) as session,
            ):
                await session.initialize()
                tools = (await session.list_tools()).tools
                self.assertEqual(
                    {t.name for t in tools},
                    {
                        "list_models",
                        "upload_reference",
                        "generate_image",
                        "get_task",
                        "download_image",
                    },
                )
                for tool in tools:
                    self.assertNotIn("api_key", str(tool.inputSchema).lower())
                listing = await session.call_tool(
                    "list_models", {"recommended_only": True}
                )
                self.assertFalse(listing.isError)
                self.assertEqual(len(listing.structuredContent["models"]), 7)
                bad = await session.call_tool(
                    "generate_image",
                    {"prompt": "cat", "reference_media_ids": ["1", "2", "3", "4"]},
                )
                self.assertTrue(bad.isError)
                self.assertNotIn(FAKE, str(bad))
            err.seek(0)
            self.assertNotIn(FAKE, err.read())
