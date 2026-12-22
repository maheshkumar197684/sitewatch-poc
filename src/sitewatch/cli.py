"""Admin CLI: `sitewatch hash-password` and `sitewatch new-site-key`."""

import argparse
import getpass
import os
import secrets
import shutil
import sys
from pathlib import Path
from typing import Any, cast

import yaml
from argon2 import PasswordHasher

from sitewatch import rtsp_check
from sitewatch.console.settings import read_sites_doc

DEFAULT_SITES_FILE = Path("config/console/sites.yaml")


def _hash_password(from_stdin: bool = False) -> int:
    if from_stdin:
        first = sys.stdin.readline().rstrip("\r\n")
    else:
        first = getpass.getpass("Password: ")
        if first != getpass.getpass("Repeat password: "):
            print("passwords do not match", file=sys.stderr)
            return 1
    if not first:
        print("password must not be empty", file=sys.stderr)
        return 1
    print(PasswordHasher().hash(first))
    return 0


def _new_site_key(site_id: str, sites_file: Path) -> int:
    if not sites_file.exists():
        example = sites_file.with_name("sites.example.yaml")
        if not example.exists():
            print(f"{sites_file} not found and no {example} to copy", file=sys.stderr)
            return 1
        shutil.copyfile(example, sites_file)
    data = read_sites_doc(sites_file)
    sites = cast("list[dict[str, Any]]", data.get("sites") or [])
    entry = next((s for s in sites if s.get("site_id") == site_id), None)
    if entry is None:
        known = ", ".join(str(s.get("site_id")) for s in sites)
        print(f"unknown site_id {site_id!r}; known: {known}", file=sys.stderr)
        return 1
    key = f"{site_id}.{secrets.token_urlsafe(32)}"
    entry["key_hash"] = PasswordHasher().hash(key)
    sites_file.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    print(key)
    print(
        f"\nShown once. Put this in the site agent's SITE_API_KEYS for {site_id}; "
        "only its hash is stored.",
        file=sys.stderr,
    )
    return 0


def _check_rtsp(env_name: str) -> int:
    url = os.environ.get(env_name, "").strip()
    if not url:
        print(
            f"{env_name} is not set; put it in .env and run "
            f"`uv run --env-file .env sitewatch check-rtsp --env {env_name}`",
            file=sys.stderr,
        )
        return 2
    if not url.lower().startswith("rtsp://"):
        print(f"{env_name} does not look like an rtsp:// URL", file=sys.stderr)
        return 2
    result = rtsp_check.run_check(url, rtsp_check.default_runner)
    print(rtsp_check.format_result(url, result))
    return 0 if result.ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="sitewatch")
    sub = parser.add_subparsers(dest="command", required=True)
    hp = sub.add_parser("hash-password", help="print an argon2 hash for the operator password")
    hp.add_argument(
        "--stdin", action="store_true", help="read the password from the first line of stdin"
    )
    nk = sub.add_parser("new-site-key", help="generate an API key for a site")
    nk.add_argument("site_id")
    nk.add_argument("--sites-file", type=Path, default=DEFAULT_SITES_FILE)
    cr = sub.add_parser(
        "check-rtsp",
        help="probe an RTSP URL read from an environment variable (never from argv)",
    )
    cr.add_argument("--env", required=True, metavar="VAR", help="name of the variable")
    args = parser.parse_args(argv)
    if args.command == "hash-password":
        return _hash_password(args.stdin)
    if args.command == "check-rtsp":
        return _check_rtsp(args.env)
    return _new_site_key(args.site_id, args.sites_file)


if __name__ == "__main__":
    sys.exit(main())
