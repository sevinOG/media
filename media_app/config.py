"""Configuration, data paths, and non-destructive Waerhouse media data migration."""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 18422
DEFAULT_BASE_URL = f"http://{DEFAULT_HOST}:{DEFAULT_PORT}"


def waerhouse_home_dir() -> Path:
    """Locate the Waerhouse data directory (used only for non-destructive read/copy migration)."""
    env = os.environ.get("WAERHOUSE_HOME", "").strip()
    if env:
        return Path(env).expanduser()
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "Waerhouse"
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    if xdg:
        return Path(xdg).expanduser() / "waerhouse"
    return Path.home() / ".local" / "share" / "waerhouse"


def default_data_dir() -> Path:
    """Standalone Media Studio data folder."""
    env = os.environ.get("MEDIA_DATA_DIR", "").strip()
    if env:
        return Path(env).expanduser()
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "Waerhouse" / "media_app"
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    if xdg:
        return Path(xdg).expanduser() / "waerhouse" / "media_app"
    return Path.home() / ".local" / "share" / "waerhouse" / "media_app"


def migrate_waerhouse_media_data(
    source_home: Path | None = None,
    dest_dir: Path | None = None,
) -> dict[str, Any]:
    """Copy existing Waerhouse media_library / media_jobs into the standalone data dir.

    NEVER deletes, moves, or modifies any files in the source Waerhouse directory.
    Idempotent: records a marker once copied and skips files already present in dest.
    """
    src_home = Path(source_home) if source_home is not None else waerhouse_home_dir()
    dst_root = Path(dest_dir) if dest_dir is not None else default_data_dir()
    marker = dst_root / ".migrated_from_waerhouse.json"
    if marker.is_file():
        return {"migrated": False, "reason": "already_migrated", "copied": 0}

    copied = 0
    copied_folders: list[str] = []
    for sub in ("media_library", "media_jobs"):
        src_sub = src_home / sub
        if not src_sub.is_dir():
            continue
        try:
            has_any = any(src_sub.iterdir())
        except OSError:
            has_any = False
        if not has_any:
            continue
        dst_sub = dst_root / sub
        dst_sub.mkdir(parents=True, exist_ok=True)
        for src_path in src_sub.rglob("*"):
            rel = src_path.relative_to(src_sub)
            dst_path = dst_sub / rel
            if src_path.is_dir():
                dst_path.mkdir(parents=True, exist_ok=True)
            elif src_path.is_file() and not dst_path.exists():
                dst_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_path, dst_path)
                copied += 1
        copied_folders.append(sub)

    if copied_folders:
        dst_root.mkdir(parents=True, exist_ok=True)
        marker.write_text(
            json.dumps({"source_home": str(src_home), "folders": copied_folders, "copied": copied}, indent=2),
            encoding="utf-8",
        )
        return {"migrated": True, "folders": copied_folders, "copied": copied}
    return {"migrated": False, "reason": "no_source_data", "copied": 0}


class MediaStore:
    """Lightweight JSON settings store for standalone Media Studio."""

    def __init__(self, root: str | Path | None = None, *, auto_migrate: bool = True) -> None:
        self.root = Path(root).expanduser() if root is not None else default_data_dir()
        self.root.mkdir(parents=True, exist_ok=True)
        if auto_migrate and root is None:
            try:
                migrate_waerhouse_media_data(dest_dir=self.root)
            except Exception:
                pass
        self._settings_path = self.root / "settings.json"

    def settings(self) -> dict[str, Any]:
        defaults: dict[str, Any] = {
            "host": DEFAULT_HOST,
            "port": DEFAULT_PORT,
            "ffmpeg_path": "",
            "max_workers": 2,
        }
        if self._settings_path.is_file():
            try:
                raw = json.loads(self._settings_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    defaults.update(raw)
            except Exception:
                pass
        return defaults

    def save_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        cur = self.settings()
        for k in ("host", "port", "ffmpeg_path", "max_workers"):
            if k in updates:
                cur[k] = updates[k]
        cur["port"] = int(cur.get("port") or DEFAULT_PORT)
        cur["max_workers"] = max(1, min(4, int(cur.get("max_workers") or 2)))
        tmp = self._settings_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(cur, indent=2), encoding="utf-8")
        os.replace(tmp, self._settings_path)
        return cur

    @property
    def library_root(self) -> Path:
        return self.root / "media_library"


def base_url_from_settings(store: MediaStore | None = None) -> str:
    env_url = os.environ.get("MEDIA_BASE_URL", "").strip()
    if env_url:
        return env_url.rstrip("/")
    st = store if store is not None else MediaStore(auto_migrate=False)
    cfg = st.settings()
    host = str(cfg.get("host") or DEFAULT_HOST).strip() or DEFAULT_HOST
    port = int(cfg.get("port") or DEFAULT_PORT)
    return f"http://{host}:{port}"
