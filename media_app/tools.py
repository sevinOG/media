"""Media Studio agent tools (local execution + HTTP proxy builders for Waerhouse)."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from media_app.jobs import MediaJobRunner
from media_app.library import MediaLibrary
from media_app.ops import contact_sheet, detect_events, probe_media, qa_check
from media_app.planner import plan_edit

MEDIA_EDITOR_TOOLS: tuple[str, ...] = (
    "media_list",
    "media_probe",
    "video_edit",
    "video_auto_edit",
    "media_job_status",
    "video_contact_sheet",
    "video_plan_edit",
    "video_qa_check",
)

TOOL_SPECS: list[dict[str, Any]] = [
    {
        "name": "media_list",
        "description": "List available videos, audio clips, images, and contact sheets in the Media Studio library.",
        "parameters": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["all", "video", "audio", "image", "sheet"]},
            },
        },
    },
    {
        "name": "media_probe",
        "description": "Inspect video/audio metadata (duration, resolution, fps, codec, audio stream) via ffprobe.",
        "parameters": {
            "type": "object",
            "properties": {
                "media_id": {"type": "string", "description": "Library media_id or filename"},
            },
            "required": ["media_id"],
        },
    },
    {
        "name": "video_contact_sheet",
        "description": "Generate a JPEG contact sheet of timestamped frames from a video in the library.",
        "parameters": {
            "type": "object",
            "properties": {
                "media_id": {"type": "string"},
                "times": {"type": "array", "items": {"type": "number"}},
                "center": {"type": "number"},
                "n_frames": {"type": "integer", "default": 9},
                "step": {"type": "number", "default": 0.5},
            },
            "required": ["media_id"],
        },
    },
    {
        "name": "video_plan_edit",
        "description": "Detect events and draft an Edit Decision List (EDL) for a video.",
        "parameters": {
            "type": "object",
            "properties": {
                "media_id": {"type": "string"},
                "style": {"type": "string", "default": "generic"},
                "target_len": {"type": "number", "default": 60.0},
                "title": {"type": "string"},
                "require_approval": {"type": "boolean", "default": False},
            },
            "required": ["media_id"],
        },
    },
    {
        "name": "video_edit",
        "description": "Submit a background ffmpeg video/audio edit job using a list of operations.",
        "parameters": {
            "type": "object",
            "properties": {
                "inputs": {"type": "array", "items": {"type": "string"}},
                "ops": {"type": "array", "items": {"type": "object"}},
                "output_name": {"type": "string", "default": "edited.mp4"},
                "gpu": {"type": "boolean", "default": True},
            },
            "required": ["inputs", "ops"],
        },
    },
    {
        "name": "video_auto_edit",
        "description": "Automatically plan and render an edited highlight video from one or more clips.",
        "parameters": {
            "type": "object",
            "properties": {
                "clips": {"type": "array", "items": {"type": "string"}},
                "title": {"type": "string", "default": "auto_edit"},
                "style": {"type": "string", "default": "generic"},
                "target_len": {"type": "number", "default": 60.0},
                "formats": {"type": "array", "items": {"type": "string"}},
                "transition": {"type": "string", "default": "auto"},
                "loudnorm": {"type": "number", "default": -14.0},
                "music_id": {"type": "string"},
                "music_gain": {"type": "number", "default": 0.4},
                "duck": {"type": "boolean", "default": True},
                "require_approval": {"type": "boolean", "default": False},
                "gpu": {"type": "boolean", "default": True},
            },
            "required": ["clips"],
        },
    },
    {
        "name": "media_job_status",
        "description": "Check progress and output of one background media job or list recent jobs.",
        "parameters": {
            "type": "object",
            "properties": {
                "job_id": {"type": "string"},
            },
        },
    },
    {
        "name": "video_qa_check",
        "description": "Run automated QA checks (black frames, frozen frames, silence, audio levels) on a video.",
        "parameters": {
            "type": "object",
            "properties": {
                "media_id": {"type": "string"},
            },
            "required": ["media_id"],
        },
    },
]

_SINGLETON_LOCK = threading.Lock()
_LIBRARIES: dict[str, MediaLibrary] = {}
_RUNNERS: dict[str, MediaJobRunner] = {}


def get_media_services(
    data_dir: str | Path,
    *,
    ffmpeg_path: str | None = None,
    max_workers: int = 2,
) -> tuple[MediaLibrary, MediaJobRunner]:
    """Return the shared MediaLibrary and MediaJobRunner for a data directory."""
    root = str((Path(data_dir) / "media_library").resolve())
    with _SINGLETON_LOCK:
        lib = _LIBRARIES.get(root)
        if lib is None:
            lib = MediaLibrary(root, ffmpeg_path=ffmpeg_path)
            _LIBRARIES[root] = lib
        elif ffmpeg_path and lib.ffmpeg_path != ffmpeg_path:
            lib.ffmpeg_path = ffmpeg_path
        runner = _RUNNERS.get(root)
        if runner is None:
            runner = MediaJobRunner(lib, max_workers=max_workers, ffmpeg_path=ffmpeg_path)
            _RUNNERS[root] = runner
        return lib, runner


def _resolve_media_path(ref: str, lib: MediaLibrary) -> Path:
    key = str(ref or "").strip()
    if not key:
        raise ValueError("media reference is empty")
    item = lib.get_item(key)
    if item is not None:
        return Path(item["path"])
    for cand in lib.list_items():
        if cand.get("name") == key or Path(str(cand.get("path") or "")).name == key:
            return Path(cand["path"])
    p = Path(key)
    if p.is_file():
        return p
    raise FileNotFoundError(f"Media item not found: {key}")


def execute_media_tool(
    tool_name: str,
    arguments: dict[str, Any] | None,
    *,
    library: MediaLibrary,
    runner: MediaJobRunner,
    room_id: str = "",
) -> dict[str, Any]:
    """Execute one Media Studio tool locally and return a JSON-serializable result dict."""
    args = dict(arguments or {})
    name = str(tool_name or "").strip()
    if name not in MEDIA_EDITOR_TOOLS:
        return {"ran": False, "status": "error", "text": f"Unknown media tool: {name}"}

    try:
        if name == "media_list":
            kind = str(args.get("kind") or "all").strip().lower()
            items = library.list_items(kind=None if kind in ("", "all") else kind)
            payload = {
                "library": [
                    {
                        "id": it["id"], "name": it["name"], "kind": it["kind"],
                        "duration": it.get("duration", 0.0), "width": it.get("width", 0),
                        "height": it.get("height", 0), "size_bytes": it.get("size_bytes", 0),
                        "qa_passed": it.get("qa_passed"),
                    }
                    for it in items
                ],
            }
            return {"ran": True, "status": "ok", "text": json.dumps(payload, indent=2)}

        if name == "media_probe":
            ref = str(args.get("media_id") or args.get("path") or "").strip()
            path = _resolve_media_path(ref, library)
            info = probe_media(path, ffmpeg_path=library.ffmpeg_path)
            return {"ran": True, "status": "ok", "text": json.dumps(info, indent=2)}

        if name == "video_contact_sheet":
            ref = str(args.get("media_id") or "").strip()
            src = _resolve_media_path(ref, library)
            out_file = library.work_dir / f"sheet_{src.stem}.jpg"
            contact_sheet(
                src, out_file,
                times=args.get("times"),
                center=args.get("center"),
                n_frames=int(args.get("n_frames") or 9),
                step=float(args.get("step") or 0.5),
                ffmpeg_path=library.ffmpeg_path,
            )
            rec = library.import_file(
                out_file, name=f"{src.stem}_sheet.jpg", kind="sheet",
                source_room_id=room_id, copy=False,
            )
            return {
                "ran": True, "status": "ok",
                "text": json.dumps({"sheet_media_id": rec["id"], "name": rec["name"], "path": rec["path"]}, indent=2),
            }

        if name == "video_plan_edit":
            ref = str(args.get("media_id") or "").strip()
            src = _resolve_media_path(ref, library)
            meta = probe_media(src, ffmpeg_path=library.ffmpeg_path)
            style = str(args.get("style") or "generic")
            events = detect_events(src, game=style, modes=("audio", "flash"), ffmpeg_path=library.ffmpeg_path)
            edl = plan_edit(
                src, events,
                duration_s=float(meta.get("duration") or 5.0),
                style=style,
                target_len=float(args.get("target_len") or 60.0),
                result_onset=args.get("result_onset"),
                result=args.get("result"),
                title=str(args.get("title") or src.stem),
            )
            edl["status"] = "pending_approval" if bool(args.get("require_approval")) else "draft"
            saved = library.save_edl(edl)
            return {"ran": True, "status": "ok", "text": json.dumps(saved, indent=2)}

        if name == "video_edit":
            raw_inputs = args.get("inputs") or ([args["media_id"]] if args.get("media_id") else [])
            if not isinstance(raw_inputs, list) or not raw_inputs:
                return {"ran": False, "status": "error", "text": "video_edit requires a non-empty 'inputs' list."}
            ops = args.get("ops") or []
            if not isinstance(ops, list) or not ops:
                return {"ran": False, "status": "error", "text": "video_edit requires a non-empty 'ops' list."}
            paths = [_resolve_media_path(str(x), library) for x in raw_inputs]
            job = runner.submit_video_edit(
                paths, ops,
                output_name=str(args.get("output_name") or "edited.mp4"),
                gpu=bool(args.get("gpu", True)),
                room_id=room_id,
            )
            return {
                "ran": True, "status": "ok",
                "text": json.dumps({"job_id": job.job_id, "status": job.status, "title": job.title}, indent=2),
            }

        if name == "video_auto_edit":
            raw_inputs = args.get("clips") or args.get("inputs") or ([args["media_id"]] if args.get("media_id") else [])
            if not isinstance(raw_inputs, list) or not raw_inputs:
                return {"ran": False, "status": "error", "text": "video_auto_edit requires 'clips'."}
            paths = [_resolve_media_path(str(x), library) for x in raw_inputs]
            music_path = _resolve_media_path(str(args["music_id"]), library) if args.get("music_id") else None
            job = runner.submit_auto_edit(
                paths,
                title=str(args.get("title") or "auto_edit"),
                style=str(args.get("style") or "generic"),
                target_len=float(args.get("target_len") or 60.0),
                formats=args.get("formats") or ["16x9"],
                transition=str(args.get("transition") or "auto"),
                loudnorm=float(args.get("loudnorm", -14.0)),
                music=music_path,
                music_gain=float(args.get("music_gain", 0.4)),
                duck=bool(args.get("duck", True)),
                require_approval=bool(args.get("require_approval", False)),
                gpu=bool(args.get("gpu", True)),
                room_id=room_id,
            )
            return {
                "ran": True, "status": "ok",
                "text": json.dumps({"job_id": job.job_id, "status": job.status, "title": job.title}, indent=2),
            }

        if name == "media_job_status":
            job_id = str(args.get("job_id") or "").strip()
            if job_id:
                job = runner.get_job(job_id)
                if job is None:
                    return {"ran": False, "status": "error", "text": f"Job not found: {job_id}"}
                return {"ran": True, "status": "ok", "text": json.dumps(job.to_dict() if hasattr(job, "to_dict") else job, indent=2)}
            jobs = [j.to_dict() if hasattr(j, "to_dict") else j for j in runner.list_jobs()]
            return {"ran": True, "status": "ok", "text": json.dumps({"jobs": jobs}, indent=2)}

        if name == "video_qa_check":
            ref = str(args.get("media_id") or "").strip()
            src = _resolve_media_path(ref, library)
            report = qa_check(src, None, library.work_dir / f"qa_{src.stem}", ffmpeg_path=library.ffmpeg_path)
            return {"ran": True, "status": "ok", "text": json.dumps(report, indent=2)}

    except Exception as exc:
        return {"ran": False, "status": "error", "text": f"{name} failed: {exc}"}

    return {"ran": False, "status": "error", "text": f"Unhandled media tool: {name}"}


def make_waerhouse_proxy_tools(base_url: str, *, timeout_s: float = 30.0) -> tuple[Any, ...]:
    """Build waerhouse.tools.registry.Tool wrappers that proxy tool calls to the Media server."""
    from waerhouse.tools.registry import Tool, ToolResult

    root_url = str(base_url or "").rstrip("/")

    def _make_handler(tool_name: str):
        def _handler(context: dict, arguments: dict) -> ToolResult:
            if not context.get("allow_video_edit"):
                return ToolResult(
                    text="Video editing is not enabled for this agent.",
                    name=tool_name,
                    declined=True,
                    status="not_allowed",
                    notice="this agent does not have video editing permission",
                )
            payload = json.dumps({
                "arguments": dict(arguments or {}),
                "room_id": str(context.get("room_id") or ""),
            }).encode("utf-8")
            req = urllib.request.Request(
                f"{root_url}/api/v1/media-lib/tools/{tool_name}",
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                    body = json.loads(resp.read().decode("utf-8", errors="replace"))
            except (urllib.error.URLError, OSError, TimeoutError) as exc:
                return ToolResult(
                    text=f"Media Studio is offline ({type(exc).__name__}). Start the standalone Media app and retry.",
                    name=tool_name,
                    ran=False,
                    status="offline",
                    notice="Media Studio is offline",
                )
            return ToolResult(
                text=str(body.get("text") or ""),
                ran=bool(body.get("ran", False)),
                name=tool_name,
                status=str(body.get("status") or "ok"),
            )

        return _handler

    return tuple(
        Tool(
            name=spec["name"],
            description=spec["description"],
            handler=_make_handler(spec["name"]),
            parameters=spec["parameters"],
        )
        for spec in TOOL_SPECS
    )
