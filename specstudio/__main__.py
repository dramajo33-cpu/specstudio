"""`python -m specstudio` — start the server (default 127.0.0.1:8000)."""
from __future__ import annotations

import os

import uvicorn

from .app import create_app
from .config import Settings


def main() -> None:
    settings = Settings.from_env()
    host = os.environ.get("SPECSTUDIO_HOST", "127.0.0.1")
    port = int(os.environ.get("SPECSTUDIO_PORT", "8000"))
    # access logs are disabled: request lines for /api never carry secrets, but there is no reason to keep them either
    uvicorn.run(create_app(settings), host=host, port=port, log_level="warning", access_log=False)


if __name__ == "__main__":
    main()
