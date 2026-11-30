"""``python -m skywatch`` is an alias for ``python -m skywatch.run``."""

import sys

from .run import main

sys.exit(main())
