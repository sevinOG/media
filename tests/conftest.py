"""Shared synthetic fixtures for Media Studio tests (zero real user videos)."""

from __future__ import annotations

import subprocess
from pathlib import Path
import pytest

from media_app.ffmpeg import find_ffmpeg


@pytest.fixture(scope="session")
def synthetic_video(tmp_path_factory) -> Path:
    ff = find_ffmpeg()
    if not ff:
        pytest.skip("ffmpeg not available")
    out = tmp_path_factory.mktemp("media_synth") / "sample_testsrc.mp4"
    subprocess.run(
        [
            ff, "-y",
            "-f", "lavfi", "-i", "testsrc=duration=2:size=320x180:rate=15",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
            str(out),
        ],
        check=True,
        capture_output=True,
    )
    return out
