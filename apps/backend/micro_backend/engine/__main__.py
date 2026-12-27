"""`python -m micro_backend.engine` 기동점.

  python -m micro_backend.engine
또는
  uvicorn micro_backend.engine.app:app --port 8787
"""

from __future__ import annotations

import logging

import uvicorn


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    from .config import load_settings

    settings = load_settings()
    uvicorn.run("micro_backend.engine.app:app", host=settings.host, port=settings.port, reload=False)


if __name__ == "__main__":
    main()
