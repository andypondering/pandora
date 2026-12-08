"""Entry point for `python -m pandora`, which the ./pandora wrapper runs."""

import sys

from pandora.cli import main

sys.exit(main())
