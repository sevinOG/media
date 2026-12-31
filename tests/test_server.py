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


async def _run_chat_attachments_and_tool_schemas_check(tmp_path, synthetic_video):
    store = MediaStore(root=tmp_path / "media_data", auto_migrate=False)
    server = MediaServer(store=store, host="127.0.0.1", port=0)
    await server.start()
    try:
        base = server.base_url
        # Simulate two extensionless Waerhouse chat media blobs (<WAERHOUSE_HOME>/media/<id>)
        wh_media = tmp_path / "wh_media"
        wh_media.mkdir(parents=True, exist_ok=True)
        blob1 = wh_media / "c52cec88058a"
        blob2 = wh_media / "50504e699f64"
        raw_bytes = synthetic_video.read_bytes()
        blob1.write_bytes(raw_bytes)
        blob2.write_bytes(raw_bytes)
        room_media = [
            {
                "id": "c52cec88058a",
                "name": "clip1.mp4",
                "kind": "video",
                "mime": "video/mp4",
                "path": str(blob1),
                "size_bytes": len(raw_bytes),
                "speaker_name": "User",
                "ts": "2026-12-31T01:19:00Z",
                "source": "chat",
            },
            {
                "id": "50504e699f64",
                "name": "clip2.mp4",
                "kind": "video",
                "mime": "video/mp4",
                "path": str(blob2),
                "size_bytes": len(raw_bytes),
                "speaker_name": "User",
                "ts": "2026-12-31T01:19:10Z",
                "source": "chat",
            },
        ]

        async with aiohttp.ClientSession() as sess:
            # 1. GET /api/v1/media-lib/tools exposes full non-empty parameter schemas
            async with sess.get(f"{base}/api/v1/media-lib/tools") as r:
                assert r.status == 200
                data = await r.json()
                specs = {t["name"]: t for t in data["tools"]}
                assert "media_probe" in specs
                assert "media_id" in specs["media_probe"]["parameters"]["properties"]
                assert "video_edit" in specs
                assert "inputs" in specs["video_edit"]["parameters"]["properties"]
                assert "ops" in specs["video_edit"]["parameters"]["properties"]

            # 2. media_list surfaces chat attachments even when the Media Library is empty
            async with sess.post(
                f"{base}/api/v1/media-lib/tools/media_list",
                json={"arguments": {}, "room_id": "room_1", "room_media": room_media},
            ) as r:
                assert r.status == 200
                body = await r.json()
                assert body["ran"] is True
                listed = json.loads(body["text"])["library"]
                ids = [it["id"] for it in listed]
                assert "c52cec88058a" in ids
                assert "50504e699f64" in ids
                assert all(it["source"] == "chat" for it in listed)

            # 3. media_probe works on an extensionless chat attachment by media_id
            async with sess.post(
                f"{base}/api/v1/media-lib/tools/media_probe",
                json={"arguments": {"media_id": "c52cec88058a"}, "room_id": "room_1", "room_media": room_media},
            ) as r:
                assert r.status == 200
                body = await r.json()
                assert body["ran"] is True
                probed = json.loads(body["text"])
                assert probed.get("width", probed.get("w")) == 320

            # 4. video_edit combines both extensionless chat attachments end-to-end
            async with sess.post(
                f"{base}/api/v1/media-lib/tools/video_edit",
                json={
                    "arguments": {
                        "inputs": ["c52cec88058a", "50504e699f64"],
                        "ops": [{"op": "concat", "transition": "cut"}],
                        "output_name": "combined.mp4",
                        "gpu": False,
                    },
                    "room_id": "room_1",
                    "room_media": room_media,
                },
            ) as r:
                assert r.status == 200
                body = await r.json()
                assert body["ran"] is True
                job_id = json.loads(body["text"])["job_id"]

            # Wait for the concat job to complete and verify the rendered output exists
            status_data = {}
            for _ in range(100):
                async with sess.post(
                    f"{base}/api/v1/media-lib/tools/media_job_status",
                    json={"arguments": {"job_id": job_id}},
                ) as r:
                    status_data = json.loads((await r.json())["text"])
                if status_data.get("status") in ("completed", "failed", "cancelled"):
                    break
                await asyncio.sleep(0.1)
            assert status_data.get("status") == "completed", status_data
            assert status_data.get("output_media_id")
    finally:
        await server.stop()


def test_tool_schemas_and_chat_attachments_video_edit(tmp_path, synthetic_video):
    asyncio.run(_run_chat_attachments_and_tool_schemas_check(tmp_path, synthetic_video))


async def _run_range_and_filters_check(tmp_path, synthetic_video):
    store = MediaStore(root=tmp_path / "media_range", auto_migrate=False)
    server = MediaServer(store=store, host="127.0.0.1", port=0)
    await server.start()
    try:
        rec = server.library.import_file(synthetic_video, name="job_demo_combined.mp4", kind="render", source_room_id="room_42")
        item_id = rec["id"]
        base = server.base_url
        async with aiohttp.ClientSession() as sess:
            # Video filter matches kind="render" and room_id filter matches source_room_id
            async with sess.get(f"{base}/api/v1/media-lib/items?kind=video&room_id=room_42") as r:
                assert r.status == 200
                items = (await r.json())["items"]
                assert [it["id"] for it in items] == [item_id]

            # HTTP Range request returns 206 Partial Content with Content-Range & video/mp4
            async with sess.get(f"{base}/api/v1/media-lib/items/{item_id}/file", headers={"Range": "bytes=0-1023"}) as r:
                assert r.status == 206
                assert r.headers.get("Accept-Ranges") == "bytes"
                assert "bytes 0-1023/" in (r.headers.get("Content-Range") or "")
                assert "video/mp4" in (r.headers.get("Content-Type") or "")
                chunk = await r.read()
                assert len(chunk) == 1024

            # Thumbnail returns valid JPEG bytes
            async with sess.get(f"{base}/api/v1/media-lib/items/{item_id}/thumb") as r:
                assert r.status == 200
                thumb_bytes = await r.read()
                assert thumb_bytes[:2] == b"\xff\xd8"
    finally:
        await server.stop()


def test_media_server_range_and_video_filter(tmp_path, synthetic_video):
    asyncio.run(_run_range_and_filters_check(tmp_path, synthetic_video))
