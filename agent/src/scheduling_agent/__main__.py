"""python -m scheduling_agent: the terminal host (see hosts/cli.py)."""
import sys

from .hosts.cli import main

sys.exit(main())
