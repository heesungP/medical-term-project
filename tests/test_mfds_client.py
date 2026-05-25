"""Smoke test for MFDS public API client.

Requires PUBLIC_DATA_API_KEY in .env (data.go.kr). Skipped otherwise.
Run manually with:  python -m tests.test_mfds_client
"""

from __future__ import annotations

import asyncio
import os
import sys


async def _run() -> int:
    if not os.environ.get("PUBLIC_DATA_API_KEY"):
        print("SKIP: PUBLIC_DATA_API_KEY not set")
        return 0
    from src.publicapi.mfds_client import MfdsClient

    client = MfdsClient()
    item = await client.lookup_item("아세트아미노펜")
    print("item:", item)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(_run()))
