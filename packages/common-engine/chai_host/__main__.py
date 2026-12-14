"""`python -m chai_host` 기동점.

  cd apps/host && ../../.venv/bin/python -m chai_host
또는
  ../../.venv/bin/uvicorn chai_host.app:app --app-dir apps/host --port 8787
"""

from __future__ import annotations

import logging

import uvicorn


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    from .config import load_settings

    settings = load_settings()
    uvicorn.run("chai_host.app:app", host=settings.host, port=settings.port, reload=False)


if __name__ == "__main__":
    main()
