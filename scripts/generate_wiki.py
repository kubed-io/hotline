#!/usr/bin/env python3
"""Generate the wiki's Tools, Resources, Configuration and Endpoints pages from the
live server.

A thin wrapper over `python -m kubed.mcp.docs`, which renders the pages.

python scripts/generate_wiki.py           # write the generated pages into wiki/
python scripts/generate_wiki.py --check   # exit 1 if any generated page is stale
"""

from __future__ import annotations

import argparse
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from kubed.mcp import docs

APP = "kubed.hotline.main:create_app"
WIKI = ROOT / "wiki"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--check", action="store_true", help="fail if a page differs from disk"
    )
    args = parser.parse_args(argv)

    if not WIKI.is_dir():
        print(
            "wiki/ directory not found (is the wiki submodule initialized?)",
            file=sys.stderr,
        )
        return 1

    code = docs.main([APP, "--check" if args.check else "--write", "--wiki", str(WIKI)])
    if args.check and code == 1:
        print("Run `python scripts/generate_wiki.py` to regenerate.", file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
