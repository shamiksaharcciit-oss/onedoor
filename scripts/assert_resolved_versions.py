"""Asserts a fresh `pip install "onedoor[service,studio]"` -- no hold-back,
nothing else pinned, exactly the line the site now publishes -- resolves
the onedoor version the caller expects, and opentelemetry-api under 1.46,
the way the released bound is relied on to, not asserted only once by hand.

The expected onedoor version is required, with no default:

    python scripts/assert_resolved_versions.py --expected-onedoor 0.14.0

A version written into this script went stale at the very next release and
turned the site-quickstart run red for a reason unrelated to the install
line. The workflow passes the version its own checkout's pyproject.toml
declares, so the check moves with each release on its own.

Called the same way from bash and PowerShell.
"""

from __future__ import annotations

import argparse
import importlib.metadata as m
import sys

OTEL_UPPER_BOUND = (1, 46)


def _parse(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="assert_resolved_versions.py",
        description="Check what a plain install of onedoor[service,studio] resolved.",
    )
    parser.add_argument(
        "--expected-onedoor",
        required=True,
        metavar="VERSION",
        help="the onedoor version the install must resolve (required; no default)",
    )
    args = parser.parse_args(argv)
    args.expected_onedoor = args.expected_onedoor.strip()
    if not args.expected_onedoor:
        parser.error("--expected-onedoor must not be empty")
    return args


def main(argv: list[str] | None = None) -> int:
    expected_onedoor = _parse(argv).expected_onedoor
    onedoor_version = m.version("onedoor")
    otel_version = m.version("opentelemetry-api")
    print("onedoor version:", onedoor_version, "(expected", expected_onedoor + ")")
    print("opentelemetry-api version:", otel_version)

    problems = []
    if onedoor_version != expected_onedoor:
        problems.append(f"expected onedoor {expected_onedoor}, resolved {onedoor_version}")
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
