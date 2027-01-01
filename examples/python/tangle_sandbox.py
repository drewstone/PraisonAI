#!/usr/bin/env python3
"""Run a command in a Tangle sandbox through PraisonAI.

Requires:
    pip install "praisonai-sandbox[tangle]"
    export TANGLE_API_KEY=sk-tan-...
"""

import asyncio
import os

from praisonai_sandbox import TangleSandbox


async def main() -> None:
    if not os.environ.get("TANGLE_API_KEY"):
        raise SystemExit("Set TANGLE_API_KEY to a key from https://id.tangle.tools/app/keys")

    sandbox = TangleSandbox()
    try:
        result = await sandbox.execute("print(sum(range(1_000_000)))")
        print(result.exit_code, result.stdout.strip())
    finally:
        await sandbox.stop()


if __name__ == "__main__":
    asyncio.run(main())
