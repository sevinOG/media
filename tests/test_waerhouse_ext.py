"""Waerhouse extension hook + proxied agent tools tests."""

from __future__ import annotations

import asyncio
import json
import threading

import pytest

from media_app.config import MediaStore
from media_app.server import MediaServer
from media_app.tools import MEDIA_EDITOR_TOOLS


def test_extension_descriptor_and_proxied_tools(tmp_path, synthetic_video):
    waerhouse = pytest.importorskip("waerhouse.extensions")
    from media_app.waerhouse_ext import get_extension

    store = MediaStore(root=tmp_path / "media_data", auto_migrate=False)
    server = MediaServer(store=store, host="127.0.0.1", port=0)
    server.library.import_file(synthetic_video, name="ext_demo.mp4")

    ready = threading.Event()
    holder: dict[str, object] = {}

    def _run():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        loop.run_until_complete(server.start())
        holder["loop"] = loop
        holder["url"] = server.base_url
        ready.set()
        try:
            loop.run_forever()
        finally:
            loop.run_until_complete(server.stop())
            loop.close()

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    assert ready.wait(timeout=5.0)
    base_url = str(holder["url"])

    try:
        ext = get_extension(base_url=base_url)
        assert ext.id == "media"
        assert ext.api_prefix == "/api/v1/media-lib"
        assert ext.mobile_module == "media.js"
        assert ext.standalone["repo"] == "sevinOG/media"
        assert ext.standalone["private"] is False
        assert ext.standalone["installer"] == "github"

        tool_map = {t.name: t for t in ext.tools}
        assert set(tool_map.keys()) == set(MEDIA_EDITOR_TOOLS)

        # Permission denied when allow_video_edit is False
        denied = tool_map["media_list"].handler({"allow_video_edit": False}, {})
        assert denied.declined is True

        # Allowed -> proxies to MediaServer
        ok = tool_map["media_list"].handler({"allow_video_edit": True}, {})
        assert ok.ran is True
        items = json.loads(ok.text)["library"]
        assert len(items) == 1
        assert items[0]["name"] == "ext_demo.mp4"
    finally:
        loop = holder["loop"]
        loop.call_soon_threadsafe(loop.stop)
        t.join(timeout=3.0)

    # Offline server returns clean offline ToolResult
    offline = tool_map["media_list"].handler({"allow_video_edit": True}, {})
    assert offline.ran is False
    assert offline.status == "offline"
