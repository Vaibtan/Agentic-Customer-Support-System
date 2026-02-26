from __future__ import annotations

import os

import uvicorn

from src.api.app import create_app


def main() -> None:
    """
    Local runtime entrypoint.

    Interactive CLI mode is intentionally removed. The supported runtime is HTTP API.
    """
    host = os.getenv("APP_HOST", "0.0.0.0")
    port = int(os.getenv("APP_PORT", "8000"))
    uvicorn.run(create_app(), host=host, port=port)


if __name__ == "__main__":
    main()
