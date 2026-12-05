"""Poll a URL until it answers, instead of a fixed sleep.

Used by the site-quickstart CI workflow to wait for the decision service
and the Studio to come up on all three OSes: a fixed `sleep N` races
however fast the runner happens to be that day, which is exactly the kind
of flake polling avoids.
"""

import argparse
import sys
import time
import urllib.error
import urllib.request


def poll(url: str, timeout: float, interval: float) -> int | None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=interval) as resp:
                return resp.status
        except urllib.error.HTTPError as e:
            return e.code
        except (urllib.error.URLError, OSError):
            time.sleep(interval)
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Poll a URL until it answers, up to a timeout; print the given log on timeout."
    )
    parser.add_argument("--url", required=True)
    parser.add_argument("--timeout", type=float, default=60.0)
    parser.add_argument("--interval", type=float, default=1.0)
    parser.add_argument("--log", help="log file to print to stderr if the URL never answers")
    args = parser.parse_args(argv)

    status = poll(args.url, args.timeout, args.interval)
    if status is None:
        print(f"TIMEOUT: {args.url} did not answer within {args.timeout:.0f}s", file=sys.stderr)
        if args.log:
            try:
                with open(args.log, encoding="utf-8", errors="replace") as f:
                    print(f.read(), file=sys.stderr)
            except OSError as e:
                print(f"(could not read {args.log}: {e})", file=sys.stderr)
        return 1
    print(f"ready: {args.url} answered HTTP {status} after polling")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
