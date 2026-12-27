#!/usr/bin/env python3
"""CircuitForge: design, simulate and check boards, logic and chips. Run with --help."""
import sys

if sys.version_info < (3, 9):
    sys.exit("CircuitForge needs Python 3.9 or newer; this is %s" % sys.version.split()[0])

sys.dont_write_bytecode = True  # keep the installed plugin folder clean

from cforge_lib.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
