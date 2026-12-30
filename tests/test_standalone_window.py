"""Offscreen Qt test for MediaWindow and MediaPage."""

from __future__ import annotations

from media_app.jobs import MediaJobRunner
from media_app.library import MediaLibrary
from media_app.ui.standalone_window import MediaWindow


def test_standalone_media_window_renders(qtbot, tmp_path, synthetic_video):
    lib = MediaLibrary(tmp_path / "media_library")
    lib.import_file(synthetic_video, name="demo_clip.mp4")
    runner = MediaJobRunner(lib, max_workers=1)
    win = MediaWindow(library=lib, runner=runner)
    qtbot.addWidget(win)
    win.show()
    qtbot.wait(50)
    assert "Media Studio" in win.windowTitle()
    assert win.page is not None
    win.close()
