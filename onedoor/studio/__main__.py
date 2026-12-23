"""`python -m onedoor.studio` — retired in onedoor 0.16.

It served the Studio without sign-in. The Studio now runs behind sign-in under
`onedoor ui` (`onedoor/ui/launcher.py`). This module only says so: whatever arguments
it is given, it opens, migrates and binds nothing, writes the text below to stderr,
and exits 2.
"""

from __future__ import annotations

import sys

RETIRED = (
    "python -m onedoor.studio was retired in onedoor 0.16: it served the Studio without sign-in.\n"
    "Run the Studio behind sign-in with onedoor ui, which takes the same --db and --studio-db flags:\n"
    "  onedoor ui --db onedoor.db --studio-db studio.db --policies policies.yaml\n"
)


def main(argv: list[str] | None = None) -> int:
    del argv  # accepted and ignored: nothing it could name is opened
    sys.stderr.write(RETIRED)
    return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
