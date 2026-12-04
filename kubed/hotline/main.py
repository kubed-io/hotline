"""Entry point for the ``hotline`` console script.

The console script is kubed-mcp's ``Cli``: it reads ``sys.argv`` and
``os.environ``, loads the config, sets up logging and runs the server that
``create_app`` builds.
"""

from __future__ import annotations

import sys

from kubed.mcp import Cli

from .app import create_app

cli = Cli("hotline", build=create_app, distribution="kubed-hotline")

if __name__ == "__main__":
    sys.exit(cli())
