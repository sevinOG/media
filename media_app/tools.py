"""Media Studio agent tools (local execution + HTTP proxy builders for Waerhouse)."""

from __future__ import annotations

import json
import os
import shutil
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

_MIME_TO_EXT: dict[str, str] = {
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "video/quicktime": ".mov",
    "video/x-matroska": ".mkv",
    "video/x-msvideo": ".avi",
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/flac": ".flac",
    "audio/ogg": ".ogg",
    "audio/mp4": ".m4a",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}

TOOL_SPECS: list[dict[str, Any]] = [
    {
        "name": "media_list",
        "description": (
            "List available videos, audio clips, images, and contact sheets in the Media Studio library "
            "and chat attachments posted in the current room."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "kind": {
                    "type": "string",
                    "enum": ["all", "video", "audio", "image", "sheet"],
                    "description": "Filter by media kind (default: all).",
                },
            },
        },
    },
    {
        "name": "media_probe",
        "description": "Inspect video/audio metadata (duration, resolution, fps, codec, audio stream) via ffprobe.",
        "parameters": {
            "type": "object",
            "properties": {
                "media_id": {
                    "type": "string",
                    "description": "Library media_id, chat attachment media_id, filename, or file path.",
                },
            },
            "required": ["media_id"],
        },
    },
    {
        "name": "video_contact_sheet",
        "description": "Generate a JPEG contact sheet of timestamped frames from a video in the library or chat.",
        "parameters": {
            "type": "object",
            "properties": {
                "media_id": {"type": "string", "description": "Library or chat attachment media_id, filename, or path."},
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
                "media_id": {"type": "string", "description": "Library or chat attachment media_id, filename, or path."},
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
        "description": (
            "Submit a background ffmpeg video/audio edit job using a list of operations "
            "(supported ops: concat/splice/transition, trim/cut, speed, layout_9x16/reframe/crop, "
            "audio/loudnorm/music, captions/text)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "inputs": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Ordered list of library media_ids, chat attachment media_ids, filenames, or paths.",
                },
                "ops": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": (
                        "Ordered edit operations, e.g. [{'op': 'concat', 'transition': 'cut'}], "
                        "{'op': 'trim', 'start': 0, 'end': 10}, {'op': 'speed', 'factor': 1.5}."
                    ),
                },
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
                "clips": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "List of library or chat attachment media_ids, filenames, or paths.",
                },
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
                "job_id": {"type": "string", "description": "Optional job_id to inspect; omit to list recent jobs."},
            },
        },
    },
    {
        "name": "video_qa_check",
        "description": "Run automated QA checks (black frames, frozen frames, silence, audio levels) on a video.",
        "parameters": {
            "type": "object",
            "properties": {
                "media_id": {"type": "string", "description": "Library or chat attachment media_id, filename, or path."},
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


def _infer_ext(name: str, mime: str) -> str:
    suffix = Path(str(name or "")).suffix.lower()
    if suffix and len(suffix) <= 8 and suffix.startswith("."):
        return suffix
    base_mime = str(mime or "").split(";", 1)[0].strip().lower()
    if base_mime in _MIME_TO_EXT:
        return _MIME_TO_EXT[base_mime]
    if base_mime.startswith("video/"):
        return ".mp4"
    if base_mime.startswith("audio/"):
        return ".mp3"
    if base_mime.startswith("image/"):
        return ".png"
    return ".bin"


def _stage_chat_media(entry: dict[str, Any], lib: MediaLibrary) -> Path:
    """Return a readable path with a proper media extension for a Waerhouse chat attachment.

    Waerhouse stores chat media as extensionless blobs under <WAERHOUSE_HOME>/media/<id>.
    This never modifies the original file; if it already has an extension, it is used directly,
    otherwise a hardlink (or copy) with the proper extension is staged under work_dir/chat_refs/.
    """
    raw_path = str(entry.get("path") or "").strip()
    if not raw_path:
        raise FileNotFoundError(f"Chat media attachment has no path: {entry.get('id') or ''}")
    src = Path(raw_path)
    if not src.is_file():
        raise FileNotFoundError(f"Chat media file not found: {src}")
    if src.suffix:
        return src
    ext = _infer_ext(str(entry.get("name") or ""), str(entry.get("mime") or ""))
    safe_id = "".join(ch for ch in str(entry.get("id") or src.name) if ch.isalnum() or ch in "_-") or "chat_media"
    stage_dir = lib.work_dir / "chat_refs"
    stage_dir.mkdir(parents=True, exist_ok=True)
    dest = stage_dir / f"{safe_id}{ext}"
    src_stat = src.stat()
    if dest.is_file():
        try:
            d_stat = dest.stat()
            if d_stat.st_size == src_stat.st_size and int(d_stat.st_mtime) == int(src_stat.st_mtime):
                return dest
        except OSError:
            pass
        try:
            dest.unlink()
        except OSError:
            pass
    try:
        os.link(src, dest)
    except OSError:
        shutil.copy2(src, dest)
    return dest


def _resolve_media_path(
    ref: str,
    lib: MediaLibrary,
    room_media: list[dict[str, Any]] | None = None,
) -> Path:
    key = str(ref or "").strip()
    if not key:
        raise ValueError("media reference is empty")
    item = lib.get_item(key)
    if item is not None:
        return Path(item["path"])
    for cand in lib.list_items():
        if cand.get("name") == key or Path(str(cand.get("path") or "")).name == key:
            return Path(cand["path"])
    for entry in room_media or ():
        if not isinstance(entry, dict):
            continue
        eid = str(entry.get("id") or "").strip()
        ename = str(entry.get("name") or "").strip()
        epath = str(entry.get("path") or "").strip()
        if key in (eid, ename, epath) or (epath and Path(epath).name == key):
            return _stage_chat_media(entry, lib)
    p = Path(key)
    if p.is_file():
        return p
    raise FileNotFoundError(f"Media item not found: {key}")


def _kind_matches(item_kind: str, requested_kind: str) -> bool:
    req = str(requested_kind or "all").strip().lower()
    if req in ("", "all"):
        return True
    k = str(item_kind or "").strip().lower()
    if req == "video":
        return k in ("video", "clip", "render")
    return k == req


def execute_media_tool(
    tool_name: str,
    arguments: dict[str, Any] | None,
    *,
    library: MediaLibrary,
    runner: MediaJobRunner,
    room_id: str = "",
    room_media: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Execute one Media Studio tool locally and return a JSON-serializable result dict."""
    args = dict(arguments or {})
    name = str(tool_name or "").strip()
    if name not in MEDIA_EDITOR_TOOLS:
        return {"ran": False, "status": "error", "text": f"Unknown media tool: {name}"}

    chat_items = [e for e in (room_media or ()) if isinstance(e, dict)]

    try:
        if name == "media_list":
            kind = str(args.get("kind") or "all").strip().lower()
            items = library.list_items(kind=None if kind in ("", "all") else kind)
            listing: list[dict[str, Any]] = []
            seen_ids: set[str] = set()
            for it in items:
                iid = str(it.get("id") or "")
                seen_ids.add(iid)
                listing.append({
                    "id": iid, "name": it["name"], "kind": it["kind"],
                    "duration": it.get("duration", 0.0), "width": it.get("width", 0),
                    "height": it.get("height", 0), "size_bytes": it.get("size_bytes", 0),
                    "qa_passed": it.get("qa_passed"),
                    "source": "library",
                })
            for entry in chat_items:
                eid = str(entry.get("id") or "").strip()
                if not eid or eid in seen_ids:
                    continue
                ekind = str(entry.get("kind") or "video").strip().lower()
                if not _kind_matches(ekind, kind):
                    continue
                seen_ids.add(eid)
                listing.append({
                    "id": eid,
                    "name": str(entry.get("name") or eid),
                    "kind": ekind,
                    "mime": str(entry.get("mime") or ""),
                    "size_bytes": int(entry.get("size_bytes") or 0),
                    "speaker_name": str(entry.get("speaker_name") or ""),
                    "ts": str(entry.get("ts") or ""),
                    "source": "chat",
                })
            payload = {"library": listing}
            return {"ran": True, "status": "ok", "text": json.dumps(payload, indent=2)}

        if name == "media_probe":
            ref = str(args.get("media_id") or args.get("path") or "").strip()
            path = _resolve_media_path(ref, library, chat_items)
            info = probe_media(path, ffmpeg_path=library.ffmpeg_path)
            return {"ran": True, "status": "ok", "text": json.dumps(info, indent=2)}

        if name == "video_contact_sheet":
            ref = str(args.get("media_id") or "").strip()
            src = _resolve_media_path(ref, library, chat_items)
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
            src = _resolve_media_path(ref, library, chat_items)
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
            paths = [_resolve_media_path(str(x), library, chat_items) for x in raw_inputs]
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
            paths = [_resolve_media_path(str(x), library, chat_items) for x in raw_inputs]
            music_path = _resolve_media_path(str(args["music_id"]), library, chat_items) if args.get("music_id") else None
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
            src = _resolve_media_path(ref, library, chat_items)
            report = qa_check(src, None, library.work_dir / f"qa_{src.stem}", ffmpeg_path=library.ffmpeg_path)
            return {"ran": True, "status": "ok", "text": json.dumps(report, indent=2)}

    except Exception as exc:
        return {"ran": False, "status": "error", "text": f"{name} failed: {exc}"}

    return {"ran": False, "status": "error", "text": f"Unhandled media tool: {name}"}


def _collect_room_media_from_context(context: dict, arguments: dict | None = None) -> list[dict[str, Any]]:
    """Collect chat media metadata + local file paths from a Waerhouse tool context."""
    store = context.get("store")
    if store is None or not hasattr(store, "home"):
        return []
    room_id = str(context.get("room_id") or "").strip()
    media_dir = Path(store.home) / "media"
    if not media_dir.is_dir():
        return []

    out: list[dict[str, Any]] = []
    seen: set[str] = set()

    def _add(media_id: str, extra: dict[str, Any] | None = None) -> None:
        mid = str(media_id or "").strip()
        if not mid or mid in seen:
            return
        blob = media_dir / mid
        if not blob.is_file():
            return
        meta: dict[str, Any] = {}
        meta_path = media_dir / f"{mid}.json"
        if meta_path.is_file():
            try:
                loaded = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    meta = loaded
            except Exception:
                pass
        mime = str((extra or {}).get("mime") or meta.get("mime") or "application/octet-stream")
        kind = str((extra or {}).get("kind") or "")
        if not kind or (kind == "image" and mime.startswith("audio")):
            if mime.startswith("video"):
                kind = "video"
            elif mime.startswith("audio"):
                kind = "audio"
            else:
                kind = "image"
        try:
            size_bytes = int(meta.get("size") or blob.stat().st_size)
        except OSError:
            size_bytes = 0
        seen.add(mid)
        out.append({
            "id": mid,
            "name": str(meta.get("name") or mid),
            "kind": kind,
            "mime": mime,
            "path": str(blob.resolve()),
            "size_bytes": size_bytes,
            "speaker_name": str((extra or {}).get("speaker_name") or ""),
            "ts": str((extra or {}).get("ts") or ""),
            "role": str((extra or {}).get("role") or ""),
            "source": "chat",
        })

    if room_id and hasattr(store, "room_media"):
        try:
            for item in store.room_media(room_id) or ():
                if isinstance(item, dict):
                    _add(str(item.get("id") or ""), item)
        except Exception:
            pass

    if isinstance(arguments, dict):
        refs: list[str] = []
        for k in ("media_id", "music_id"):
            if arguments.get(k):
                refs.append(str(arguments[k]))
        for k in ("inputs", "clips"):
            vals = arguments.get(k)
            if isinstance(vals, list):
                refs.extend(str(v) for v in vals if v)
        for ref in refs:
            if "/" not in ref and "\\" not in ref:
                _add(ref)

    return out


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
            args_dict = dict(arguments or {})
            payload_obj: dict[str, Any] = {
                "arguments": args_dict,
                "room_id": str(context.get("room_id") or ""),
            }
            room_media = _collect_room_media_from_context(context, args_dict)
            if room_media:
                payload_obj["room_media"] = room_media
            payload = json.dumps(payload_obj).encode("utf-8")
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
