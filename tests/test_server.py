"""Standalone MediaServer HTTP API + mobile assets + tool proxy tests."""

from __future__ import annotations

import asyncio
import json

import aiohttp

from media_app.config import MediaStore
from media_app.server import MediaServer


async def _run_server_checks(tmp_path, synthetic_video):
    store = MediaStore(root=tmp_path / "media_data", auto_migrate=False)
    server = MediaServer(store=store, host="127.0.0.1", port=0)
    await server.start()
    try:
        base = server.base_url
        async with aiohttp.ClientSession() as sess:
            async with sess.get(f"{base}/api/v1/health") as r:
                assert r.status == 200
                h = await r.json()
                assert h["ok"] is True
                assert h["service"] == "media"

            form = aiohttp.FormData()
            form.add_field("file", synthetic_video.read_bytes(), filename="sample.mp4", content_type="video/mp4")
            async with sess.post(f"{base}/api/v1/media-lib/upload", data=form) as r:
                assert r.status == 201
                uploaded = (await r.json())["item"]
                item_id = uploaded["id"]

            async with sess.get(f"{base}/api/v1/media-lib/items") as r:
                assert r.status == 200
                items = (await r.json())["items"]
                assert any(it["id"] == item_id for it in items)

            async with sess.get(f"{base}/api/v1/media-lib/items/{item_id}/file") as r:
                assert r.status == 200
                assert len(await r.read()) > 100

            async with sess.post(
                f"{base}/api/v1/media-lib/tools/media_probe",
                json={"arguments": {"media_id": item_id}},
            ) as r:
                assert r.status == 200
                body = await r.json()
                assert body["ran"] is True
                probed = json.loads(body["text"])
                assert probed.get("width", probed.get("w")) == 320

            async with sess.get(f"{base}/mobile/media.js") as r:
                assert r.status == 200
                assert "export function mount" in await r.text()
            async with sess.get(f"{base}/mobile/media.css") as r:
                assert r.status == 200
                assert ".media-screen" in await r.text()

            async with sess.delete(f"{base}/api/v1/media-lib/items/{item_id}") as r:
                assert r.status == 200
                assert (await r.json())["deleted"] is True
    finally:
        await server.stop()


def test_media_server_endpoints(tmp_path, synthetic_video):
    asyncio.run(_run_server_checks(tmp_path, synthetic_video))
