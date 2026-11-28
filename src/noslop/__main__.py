"""CLI: python -m noslop briefs/02-nike.md [--seed N] [--out outputs]"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time

from noslop import pipeline


def main() -> int:
    ap = argparse.ArgumentParser(prog="noslop", description="Brief in, finished vertical ad out.")
    ap.add_argument("briefs", nargs="+", help="brief markdown file(s)")
    ap.add_argument("--seed", type=int, default=None, help="reproducible run")
    ap.add_argument("--out", default="outputs", help="output root (default: outputs)")
    args = ap.parse_args()

    async def all_briefs() -> list:
        return await asyncio.gather(*(pipeline.run(b, args.seed, args.out) for b in args.briefs),
                                    return_exceptions=True)

    t0 = time.perf_counter()
    results = asyncio.run(all_briefs())
    failed = 0
    for brief, res in zip(args.briefs, results):
        if isinstance(res, Exception):
            failed += 1
            print(f"FAIL {brief}: {type(res).__name__}: {res}")
        else:
            print(f"OK   {brief} -> {res}")
    print(f"done in {time.perf_counter() - t0:.0f}s")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
