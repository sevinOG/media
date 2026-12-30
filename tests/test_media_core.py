"""Core library, ffmpeg ops, EDL, jobs, and non-destructive migration tests."""

from __future__ import annotations

import json
import time
from pathlib import Path

from media_app.config import migrate_waerhouse_media_data
from media_app.edl import normalize_edl
from media_app.jobs import MediaJobRunner
from media_app.library import MediaLibrary
from media_app.ops import contact_sheet, probe_media, qa_check
from media_app.tools import execute_media_tool


def test_library_import_probe_and_contact_sheet(tmp_path, synthetic_video):
    lib = MediaLibrary(tmp_path / "media_library")
    rec = lib.import_file(synthetic_video, name="clip_a.mp4")
    assert rec["kind"] in ("clip", "video")
    assert rec["duration"] > 1.0
    assert lib.get_item(rec["id"]) is not None

    info = probe_media(Path(rec["path"]))
    assert info.get("width", info.get("w")) == 320
    assert info.get("height", info.get("h")) == 180

    sheet = tmp_path / "sheet.jpg"
    contact_sheet(Path(rec["path"]), sheet, n_frames=4, step=0.4)
    assert sheet.is_file() and sheet.stat().st_size > 100

    qa = qa_check(Path(rec["path"]), None, tmp_path / "qa")
    assert isinstance(qa, dict)
    assert "passed" in qa


def test_edl_normalize_and_job_runner(tmp_path, synthetic_video):
    edl = normalize_edl({"title": "demo", "clips": [{"src": str(synthetic_video), "start": 0.0, "end": 1.0}]})
    assert edl["title"] == "demo"
    assert len(edl["clips"]) == 1

    lib = MediaLibrary(tmp_path / "media_library")
    rec = lib.import_file(synthetic_video, name="clip_job.mp4")
    runner = MediaJobRunner(lib, max_workers=1)
    res = execute_media_tool("media_list", {}, library=lib, runner=runner)
    assert res["ran"] is True
    data = json.loads(res["text"])
    assert len(data["library"]) == 1

    edit_res = execute_media_tool(
        "video_edit",
        {"inputs": [rec["id"]], "ops": [{"op": "trim", "start": 0.0, "end": 1.0}], "output_name": "trimmed.mp4", "gpu": False},
        library=lib,
        runner=runner,
    )
    assert edit_res["ran"] is True
    job_id = json.loads(edit_res["text"])["job_id"]
    status = ""
    for _ in range(80):
        st = runner.get_job(job_id)
        status = st["status"] if isinstance(st, dict) else getattr(st, "status", "")
        if status in ("completed", "failed"):
            break
        time.sleep(0.1)
    assert status == "completed"


def test_migrate_waerhouse_media_data_copies_without_deleting(tmp_path):
    wh_home = tmp_path / "waerhouse_home"
    src_lib = wh_home / "media_library"
    src_lib.mkdir(parents=True)
    src_file = src_lib / "index.json"
    src_file.write_text('{"items": [{"id": "demo1"}]}', encoding="utf-8")
    src_clip = src_lib / "clips" / "demo.mp4"
    src_clip.parent.mkdir(parents=True)
    src_clip.write_bytes(b"synthetic-bytes")

    dest = tmp_path / "media_app_data"
    res1 = migrate_waerhouse_media_data(source_home=wh_home, dest_dir=dest)
    assert res1["migrated"] is True
    assert res1["copied"] == 2
    assert (dest / "media_library" / "index.json").is_file()
    assert (dest / "media_library" / "clips" / "demo.mp4").read_bytes() == b"synthetic-bytes"
    # Original MUST remain completely untouched
    assert src_file.is_file()
    assert src_clip.read_bytes() == b"synthetic-bytes"

    # Second run is idempotent
    res2 = migrate_waerhouse_media_data(source_home=wh_home, dest_dir=dest)
    assert res2["migrated"] is False
    assert res2["reason"] == "already_migrated"
