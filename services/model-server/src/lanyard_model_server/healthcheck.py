"""Container health check: exits 0 when the model is loaded and the server answers."""

from __future__ import annotations

import sys
import urllib.request

from lanyard_model_server.settings import ModelServerSettings


def ready() -> bool:
    port = ModelServerSettings().port
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health/ready", timeout=3) as response:
            return bool(response.status == 200)
    except OSError:
        return False


if __name__ == "__main__":
    sys.exit(0 if ready() else 1)
