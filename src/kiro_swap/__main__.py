"""`python -m kiro_swap` runs the same command line as `kswap`."""

import sys

from .cli import main

sys.exit(main())
