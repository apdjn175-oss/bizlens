"""Local entry point for BizLens.

Binds to 127.0.0.1 with debug mode disabled by default.
"""

from __future__ import annotations

import os

from bizlens import create_app

app = create_app()

if __name__ == "__main__":
    host = os.environ.get("BIZLENS_HOST", "127.0.0.1")
    port = int(os.environ.get("BIZLENS_PORT", "5000"))
    debug_enabled = os.environ.get("BIZLENS_DEBUG", "0") == "1"
    app.run(host=host, port=port, debug=debug_enabled)
