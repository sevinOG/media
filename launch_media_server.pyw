"""Windowless launcher for the standalone Media Studio HTTP server.

Run with pythonw.exe on Windows (no console window).
"""

import sys
from media_app.server import main

if __name__ == "__main__":
    sys.exit(main())
