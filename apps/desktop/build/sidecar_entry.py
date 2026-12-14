"""PyInstaller entry for the Micro Agent sidecar / headless binary (micro-agent[.exe]).

The binary is the same `micro-agent` CLI as the dev checkout: no arguments = `serve`.
The desktop shell starts it with CHAI_PRODUCT=CHAI, CHAI_HOST_PORT, CHAI_DATA_DIR and CHAI_WEB_DIR.
"""
import sys

from micro_backend.cli import main

if __name__ == "__main__":
    sys.exit(main())
