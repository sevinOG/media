"""Standalone desktop GUI window for Media Studio (launch_media.pyw)."""

from __future__ import annotations

import argparse
import asyncio
import sys
import threading

from PySide6.QtWidgets import QApplication, QMainWindow

from media_app.config import MediaStore, base_url_from_settings
from media_app.server import MediaServer
from media_app.ui.media_page import MediaPage


class MediaWindow(QMainWindow):
    def __init__(
        self,
        *,
        base_url: str = "",
        library=None,
        runner=None,
    ) -> None:
        super().__init__()
        self.setWindowTitle("Media Studio — Local Video & Audio Editor")
        self.resize(1140, 780)
        self.page = MediaPage(self, base_url=base_url, library=library, runner=runner)
        self.setCentralWidget(self.page)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Standalone Media Studio desktop GUI.")
    parser.add_argument("--base-url", default="", help="Connect to an already-running Media server URL")
    parser.add_argument("--embed-server", action="store_true", help="Also run an embedded Media server in-process")
    parser.add_argument("--data-dir", default=None, help="Override Media Studio data directory")
    args = parser.parse_args(argv)

    server_thread = None
    loop = None
    server = None
    base_url = args.base_url.strip()
    store = MediaStore(root=args.data_dir) if args.data_dir else MediaStore()

    if args.embed_server and not base_url:
        ready = threading.Event()
        holder: dict[str, str] = {}

        def _run_srv():
            nonlocal loop, server
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            server = MediaServer(store=store)
            loop.run_until_complete(server.start())
            holder["url"] = server.base_url
            ready.set()
            try:
                loop.run_forever()
            finally:
                loop.run_until_complete(server.stop())
                loop.close()

        server_thread = threading.Thread(target=_run_srv, name="media-server", daemon=True)
        server_thread.start()
        ready.wait(timeout=5.0)
        base_url = holder.get("url", base_url_from_settings(store))

    app = QApplication.instance() or QApplication(sys.argv)
    win = MediaWindow(
        base_url=base_url or base_url_from_settings(store),
        library=server.library if server is not None else None,
        runner=server.runner if server is not None else None,
    )
    win.show()
    rc = app.exec()
    if loop is not None and loop.is_running():
        loop.call_soon_threadsafe(loop.stop)
    if server_thread is not None:
        server_thread.join(timeout=3.0)
    return rc


if __name__ == "__main__":
    sys.exit(main())
