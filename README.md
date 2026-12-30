# Media Studio

Standalone local Media Studio application (HTTP server, desktop GUI, mobile web UI, and Waerhouse extension).

- **Local library**: import, browse, preview, and manage videos, audio, images, and contact sheets.
- **FFmpeg editor & background jobs**: trim, cut, speed, zoom, concat, audio finish/loudnorm, auto-edit, contact sheets, and QA checks.
- **EDL planner & review**: auto-plan edits with approval/rejection flow.
- **Standalone HTTP server**: listens on `127.0.0.1:18422` by default.
- **Waerhouse extension**: plugs into Waerhouse via the `waerhouse.extensions` entry point or `extension.json`, adding the Media desktop/mobile tab and 8 agent tools proxied to the local Media server.

## Quick start

```bash
pip install -e ".[gui]"
pythonw launch_media.pyw --embed-server
```

Or run only the headless server:

```bash
pythonw launch_media_server.pyw
```
