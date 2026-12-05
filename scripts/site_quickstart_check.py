"""Shared HTTP checker for the site's "check it works" demonstrations.

Reads a case table (a YAML file like site_quickstart_cases.yaml) and runs
every row, in order, against one already-running service. The same
script, called the same way from bash and PowerShell, drives all three
OSes in the site-quickstart CI workflow -- and, later, is what
onedoor.smoke's own case table is seeded from, by value, not by import:
this script runs against a *released* onedoor from PyPI, which has no
onedoor.smoke module to share.

Never prints a key, including in a failure line.
"""

import argparse
import json
import sys
import urllib.error
import urllib.request

import yaml


def load_cases(path: str) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f)
    return data["cases"]


def send(base_url: str, case: dict, decide_key: str, admin_key: str) -> tuple[int, object]:
    url = base_url.rstrip("/") + case["path"]
    headers: dict[str, str] = {}
    key = case.get("key", "none")
    if key == "decide":
        headers["Authorization"] = f"Bearer {decide_key}"
    elif key == "admin":
        headers["Authorization"] = f"Bearer {admin_key}"
    elif key != "none":
        raise ValueError(f"case {case['name']!r}: unknown key kind {key!r}")

    data = None
    if "body" in case:
        data = json.dumps(case["body"]).encode("utf-8")
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=data, headers=headers, method=case["method"])
    try:
        with urllib.request.urlopen(req) as resp:
            body = resp.read()
            return resp.status, json.loads(body) if body else None
    except urllib.error.HTTPError as e:
        body = e.read()
        return e.code, json.loads(body) if body else None


def check(name: str, actual: object, expect: dict) -> list[str]:
    if expect.get("list_nonempty"):
        if not isinstance(actual, list) or not actual:
            return [f"{name}: expected a non-empty list, got {actual!r}"]
        return []
    if not isinstance(actual, dict):
        return [f"{name}: expected a JSON object, got {actual!r}"]
    problems = []
    for field, want in expect.items():
        got = actual.get(field)
        if got != want:
            problems.append(f"{name}: field {field!r} expected {want!r}, got {got!r}")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run a shared case table against a running onedoor service."
    )
    parser.add_argument("--url", required=True, help="base URL, e.g. http://127.0.0.1:8099")
    parser.add_argument("--decide-key", required=True)
    parser.add_argument("--admin-key", required=True)
    parser.add_argument("--cases", required=True, help="path to the case-table YAML file")
    args = parser.parse_args(argv)

    cases = load_cases(args.cases)
    failures: list[str] = []
    for case in cases:
        try:
            status, actual = send(args.url, case, args.decide_key, args.admin_key)
        except (urllib.error.URLError, OSError, ValueError) as e:
            failures.append(f"{case['name']}: request failed: {e}")
            print(f"  FAIL  {case['name']}: request failed: {e}")
            continue
        problems = check(case["name"], actual, case.get("expect", {}))
        if problems:
            failures.extend(problems)
            print(f"  FAIL  {case['name']}: HTTP {status}, {actual}")
            for p in problems:
                print(f"        {p}")
        else:
            print(f"  PASS  {case['name']}: HTTP {status}")

    if failures:
        print(f"CHECK FAILED: {len(failures)} mismatch(es) of {len(cases)} case(s)")
        return 1
    print(f"CHECK OK: all {len(cases)} case(s) matched")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
