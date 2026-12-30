"""Waerhouse extension entry point for the standalone Media Studio app."""

from __future__ import annotations

from pathlib import Path

from media_app.config import base_url_from_settings
from media_app.tools import make_waerhouse_proxy_tools

MEDIA_ICON_SVG = '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M10 9l5 3-5 3z"/>'
MOBILE_DIR = Path(__file__).resolve().parent / "mobile_web"
APP_DIR = Path(__file__).resolve().parent.parent

STANDALONE = {
    "launch": ["{pythonw}", "{dir}/launch_media.pyw"],
    "cwd": "{dir}",
    "detect": ["{dir}/launch_media.pyw"],
    "dir": str(APP_DIR),
    "repo": "sevinOG/media",
    "private": False,
    "installer": "github",
}


def _make_desktop_widget(window, ext):
    from media_app.ui.media_page import MediaPage

    return MediaPage(window=window, base_url=ext.base_url)


def get_extension(*, base_url: str | None = None):
    """Return a waerhouse.extensions.Extension pointing at the standalone Media server."""
    from waerhouse.extensions import Extension

    url = (base_url or base_url_from_settings()).rstrip("/")
    return Extension(
        id="media",
        label="Media",
        icon_svg=MEDIA_ICON_SVG,
        base_url=url,
        health_path="/api/v1/health",
        api_prefix="/api/v1/media-lib",
        mobile_module="media.js",
        mobile_css="media.css",
        mobile_dir=MOBILE_DIR,
        desktop_widget_factory=_make_desktop_widget,
        tools=make_waerhouse_proxy_tools(url),
        nav_order=45,
        description="Standalone local Media Studio: library, ffmpeg render jobs, EDL review, and agent video tools.",
        standalone=dict(STANDALONE),
    )
