"""Standalone HTTP server for Media Studio (library, jobs, EDLs, agent tool proxy, mobile UI)."""

from __future__ import annotations

import argparse
import asyncio
import json
import mimetypes
import signal
import sys
from pathlib import Path
from typing import Any

from aiohttp import web

from media_app import __version__
from media_app.config import DEFAULT_HOST, DEFAULT_PORT, MediaStore
from media_app.ffmpeg import find_ffmpeg
from media_app.jobs import MediaJobRunner
from media_app.library import MediaLibrary
from media_app.tools import TOOL_SPECS, execute_media_tool

MOBILE_DIR = Path(__file__).resolve().parent / "mobile_web"


def _json_error(status: int, code: str, message: str) -> web.Response:
    return web.json_response({"error": code, "message": message}, status=status)


def _resolve_mobile_file(tail: str) -> Path | None:
    rel = (tail or "").lstrip("/")
    if not rel or ".." in Path(rel).parts:
        return None
    root = MOBILE_DIR.resolve()
    target = (root / rel).resolve()
    if root not in target.parents and target != root:
        return None
    return target if target.is_file() else None


class MediaServer:
    """Async standalone aiohttp server hosting Media Studio endpoints."""

    def __init__(
        self,
        store: MediaStore | None = None,
        *,
        host: str | None = None,
        port: int | None = None,
        ffmpeg_path: str | None = None,
    ) -> None:
        self.store = store if store is not None else MediaStore()
        cfg = self.store.settings()
        self.host = host if host is not None else str(cfg.get("host") or DEFAULT_HOST)
        self.port = int(port if port is not None else int(cfg.get("port") or DEFAULT_PORT))
        ff = ffmpeg_path if ffmpeg_path is not None else (str(cfg.get("ffmpeg_path") or "").strip() or None)
        self.library = MediaLibrary(self.store.library_root, ffmpeg_path=ff)
        self.runner = MediaJobRunner(
            self.library,
            max_workers=int(cfg.get("max_workers") or 2),
            ffmpeg_path=ff,
        )
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None
        self.bound_port: int = self.port

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.bound_port}"

    def build_app(self) -> web.Application:
        app = web.Application(client_max_size=512 * 1024 * 1024)
        app.router.add_get("/api/v1/health", self._health)
        app.router.add_get("/api/v1/media-lib/items", self._list_items)
        app.router.add_post("/api/v1/media-lib/upload", self._upload_item)
        app.router.add_get("/api/v1/media-lib/items/{item_id}/file", self._item_file)
        app.router.add_get("/api/v1/media-lib/items/{item_id}/thumb", self._item_thumb)
        app.router.add_delete("/api/v1/media-lib/items/{item_id}", self._delete_item)
        app.router.add_get("/api/v1/media-lib/jobs", self._list_jobs)
        app.router.add_post("/api/v1/media-lib/jobs/{job_id}/cancel", self._cancel_job)
        app.router.add_get("/api/v1/media-lib/edls", self._list_edls)
        app.router.add_post("/api/v1/media-lib/edls/{edl_id}/approve", self._approve_edl)
        app.router.add_post("/api/v1/media-lib/edls/{edl_id}/reject", self._reject_edl)
        app.router.add_get("/api/v1/media-lib/tools", self._list_tools)
        app.router.add_post("/api/v1/media-lib/tools/{tool_name}", self._run_tool)
        app.router.add_get("/mobile/{tail:.*}", self._mobile_asset)
        return app

    async def start(self) -> None:
        app = self.build_app()
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        self._site = web.TCPSite(self._runner, self.host, self.port)
        await self._site.start()
        sockets = getattr(self._site, "_server", None)
        if sockets is not None and getattr(sockets, "sockets", None):
            self.bound_port = int(sockets.sockets[0].getsockname()[1])

    async def stop(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
            self._site = None

    async def _health(self, request: web.Request) -> web.Response:
        return web.json_response({
            "ok": True,
            "service": "media",
            "version": __version__,
            "ffmpeg": bool(find_ffmpeg(self.library.ffmpeg_path)),
            "items": len(self.library.list_items()),
            "jobs": len(self.runner.list_jobs()),
        })

    async def _list_items(self, request: web.Request) -> web.Response:
        kind = (request.query.get("kind") or "all").strip().lower()
        room_id = (request.query.get("room_id") or "").strip()
        items = self.library.list_items(
            kind="" if kind in ("", "all") else kind,
            room_id=room_id,
        )
        return web.json_response({"items": items})

    async def _upload_item(self, request: web.Request) -> web.Response:
        reader = await request.multipart()
        field = await reader.next() if reader is not None else None
        if field is None:
            return _json_error(400, "bad_request", "No file uploaded.")
        filename = Path(field.filename or "upload.bin").name
        tmp_path = self.library.work_dir / f"upload_{filename}"
        tmp_path.parent.mkdir(parents=True, exist_ok=True)
        with tmp_path.open("wb") as fh:
            while True:
                chunk = await field.read_chunk(size=1024 * 1024)
                if not chunk:
                    break
                fh.write(chunk)
        item = self.library.import_file(tmp_path, name=filename, copy=False)
        return web.json_response({"item": item}, status=201)

    async def _item_file(self, request: web.Request) -> web.StreamResponse:
        item_id = request.match_info["item_id"]
        item = self.library.get_item(item_id)
        if item is None:
            return _json_error(404, "not_found", "Media item not found.")
        path = Path(str(item.get("path") or ""))
        if not path.is_file():
            return _json_error(404, "not_found", "Media file missing on disk.")
        ctype, _ = mimetypes.guess_type(path.name)
        headers = {"Accept-Ranges": "bytes"}
        if ctype:
            headers["Content-Type"] = ctype
        return web.FileResponse(path, headers=headers)

    async def _item_thumb(self, request: web.Request) -> web.StreamResponse:
        item_id = request.match_info["item_id"]
        item = self.library.get_item(item_id)
        if item is None:
            return _json_error(404, "not_found", "Media item not found.")
        thumb = Path(str(item.get("thumb_path") or ""))
        if thumb.is_file() and thumb.stat().st_size > 0:
            return web.FileResponse(thumb, headers={"Content-Type": "image/jpeg"})
        path = Path(str(item.get("path") or ""))
        if path.is_file():
            try:
                generated = await asyncio.to_thread(
                    self.library.ensure_thumbnail,
                    str(item.get("id") or item_id),
                    path,
                    kind=str(item.get("kind") or "clip"),
                )
                if generated.is_file():
                    return web.FileResponse(generated, headers={"Content-Type": "image/jpeg"})
            except Exception:
                pass
            if item.get("kind") in ("image", "sheet"):
                return web.FileResponse(path)
        return _json_error(404, "not_found", "No thumbnail available.")

    async def _delete_item(self, request: web.Request) -> web.Response:
        item_id = request.match_info["item_id"]
        ok = self.library.delete_item(item_id)
        if not ok:
            return _json_error(404, "not_found", "Media item not found.")
        return web.json_response({"deleted": True, "id": item_id})

    async def _list_jobs(self, request: web.Request) -> web.Response:
        return web.json_response({"jobs": [j.to_dict() if hasattr(j, "to_dict") else j for j in self.runner.list_jobs()]})

    async def _cancel_job(self, request: web.Request) -> web.Response:
        job_id = request.match_info["job_id"]
        ok = self.runner.cancel_job(job_id)
        return web.json_response({"cancelled": bool(ok), "job_id": job_id})

    async def _list_edls(self, request: web.Request) -> web.Response:
        return web.json_response({"edls": self.library.list_edls()})

    async def _approve_edl(self, request: web.Request) -> web.Response:
        edl_id = request.match_info["edl_id"]
        edl = self.library.get_edl(edl_id)
        if edl is None:
            return _json_error(404, "not_found", "EDL not found.")
        try:
            body = await request.json()
        except Exception:
            body = {}
        clips = body.get("clips") if isinstance(body, dict) else None
        if isinstance(clips, list):
            edl["clips"] = clips
        edl["status"] = "approved"
        self.library.save_edl(edl)
        job = self.runner.approve_edl(edl_id, updated_edl=edl)
        return web.json_response({"edl": edl, "job": (job.to_dict() if hasattr(job, "to_dict") else job) if job is not None else None})

    async def _reject_edl(self, request: web.Request) -> web.Response:
        edl_id = request.match_info["edl_id"]
        edl = self.library.get_edl(edl_id)
        if edl is None:
            return _json_error(404, "not_found", "EDL not found.")
        edl["status"] = "rejected"
        self.library.save_edl(edl)
        self.runner.reject_edl(edl_id)
        return web.json_response({"edl": edl})

    async def _list_tools(self, request: web.Request) -> web.Response:
        return web.json_response({"tools": TOOL_SPECS})

    async def _run_tool(self, request: web.Request) -> web.Response:
        tool_name = request.match_info["tool_name"]
        try:
            body = await request.json()
        except Exception:
            body = {}
        arguments = body.get("arguments") if isinstance(body, dict) else {}
        room_id = str(body.get("room_id") or "") if isinstance(body, dict) else ""
        room_media = body.get("room_media") if isinstance(body, dict) else None
        result = await asyncio.to_thread(
            execute_media_tool,
            tool_name,
            arguments if isinstance(arguments, dict) else {},
            library=self.library,
            runner=self.runner,
            room_id=room_id,
            room_media=room_media if isinstance(room_media, list) else None,
        )
        return web.json_response(result)

    async def _mobile_asset(self, request: web.Request) -> web.StreamResponse:
        tail = request.match_info.get("tail", "")
        path = _resolve_mobile_file(tail)
        if path is None:
            return _json_error(404, "not_found", "Mobile asset not found.")
        return web.FileResponse(path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Standalone Media Studio HTTP server.")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--data-dir", default=None)
    args = parser.parse_args(argv)

    store = MediaStore(root=args.data_dir) if args.data_dir else MediaStore()
    server = MediaServer(store=store, host=args.host, port=args.port)

    async def _run() -> None:
        await server.start()
        stop_event = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop_event.set)
            except NotImplementedError:
                pass
        try:
            await stop_event.wait()
        finally:
            await server.stop()

    try:
        asyncio.run(_run())
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
