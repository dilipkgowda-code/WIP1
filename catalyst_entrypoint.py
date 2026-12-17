"""Catalyst AppSail entry point for the local application-flow demo."""
from __future__ import annotations

import os
from http.server import ThreadingHTTPServer
from pathlib import Path
from runpy import run_path

ROOT = Path(__file__).resolve().parent
application = run_path(str(ROOT / "application-flow" / "server.py"), run_name="wip_application_flow")
port = int(os.environ.get("X_ZOHO_CATALYST_LISTEN_PORT", "8000"))
server = ThreadingHTTPServer(("0.0.0.0", port), application["Handler"])
print(f"WIP AppSail demo listening on port {port}")
try:
    server.serve_forever()
finally:
    server.server_close()

