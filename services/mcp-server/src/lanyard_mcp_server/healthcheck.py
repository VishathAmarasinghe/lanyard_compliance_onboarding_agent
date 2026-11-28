"""Container health check: the server answers its health route."""

from __future__ import annotations

import os
import sys
import urllib.request


def main() -> None:
    port = os.environ.get("MCP_SERVER_PORT", "8095")
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=3) as response:
            sys.exit(0 if response.status == 200 else 1)
    except OSError:
        sys.exit(1)


if __name__ == "__main__":
    main()
