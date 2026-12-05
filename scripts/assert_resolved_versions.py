"""Asserts a fresh `pip install "onedoor[service,studio]"` -- no hold-back,
nothing else pinned, exactly the line the site now publishes -- resolves
onedoor 0.13.1 and opentelemetry-api under 1.46, the way the released bound
(0.13.1's own [service]/[studio]/[dev] fix) is relied on to, not asserted
only once by hand.

Called the same way from bash and PowerShell, no arguments.
"""

from __future__ import annotations

import importlib.metadata as m
import sys

EXPECTED_ONEDOOR = "0.13.1"
OTEL_UPPER_BOUND = (1, 46)


def main() -> int:
    onedoor_version = m.version("onedoor")
    otel_version = m.version("opentelemetry-api")
    print("onedoor version:", onedoor_version)
    print("opentelemetry-api version:", otel_version)

    problems = []
    if onedoor_version != EXPECTED_ONEDOOR:
        problems.append(f"expected onedoor {EXPECTED_ONEDOOR}, resolved {onedoor_version}")
    otel_major, otel_minor = (int(x) for x in otel_version.split(".")[:2])
    if (otel_major, otel_minor) >= OTEL_UPPER_BOUND:
        bound = ".".join(str(x) for x in OTEL_UPPER_BOUND)
        problems.append(f"expected opentelemetry-api <{bound}, resolved {otel_version}")

    if problems:
        for p in problems:
            print("FAIL:", p, file=sys.stderr)
        return 1
    print("OK: resolved versions match what the site's plain install line is relied on to give")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
