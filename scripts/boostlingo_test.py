"""Read-only smoke test for IRCO's Boostlingo scheduling system.

Signs in to https://irco.interpretmanager.com (the same API the web app
uses), then reads your profile, the dictionaries (languages, service
types, appointment states, ...), the appointments around today and the
scheduled-call count. It never creates, changes or cancels anything.

Credentials come from .env in the project root (see .env.example). If
the password isn't set there, you'll be prompted for it.

    python scripts/boostlingo_test.py
    python scripts/boostlingo_test.py --save

By default only record counts and field names are printed, not the data
itself (appointments and calls contain client details). --save writes
each full response to output/boostlingo/ (ignored by git).

Endpoints come from Boostlingo's OpenAPI spec
(https://qa.boostlingo.com/swagger/v1/swagger.json), checked against the
requests the IRCO web app makes. It's the API behind Boostlingo's own web
app, not a documented public API, so it can change without notice.
"""

import argparse
import getpass
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BASE_URL = "https://irco.interpretmanager.com"
TIMEOUT = 30  # seconds
PAUSE = 0.5  # seconds between requests


def sign_in(base_url: str, email: str, password: str) -> dict:
    """POST /api/web/account/signin -> {token, refreshToken, userAccountId, role, ...}."""
    resp = requests.post(
        f"{base_url}/api/web/account/signin",
        json={"email": email, "password": password},
        timeout=TIMEOUT,
    )
    if resp.status_code != 200:
        sys.exit(f"Sign-in failed: HTTP {resp.status_code}\n{resp.text[:500]}")
    data = resp.json()
    if not data.get("token"):
        sys.exit(
            "Sign-in returned no token (it may need a multi-factor code).\n"
            f"Response keys: {list(data)}"
        )
    return data


def call(base_url: str, token: str, method: str, path: str, q: dict | None = None,
         body: dict | None = None):
    """Call an /api/web endpoint.

    GET filters go in a JSON-encoded `q` query parameter (paged lists start at
    pageIndex 1). A few searches, like the appointment list, are POSTs with the
    filters in the body; they still only read.
    """
    params = {"q": json.dumps(q, separators=(",", ":"))} if q is not None else None
    resp = requests.request(
        method,
        f"{base_url}{path}",
        params=params,
        json=body,
        headers={"Authorization": f"Bearer {token}"},
        timeout=TIMEOUT,
    )
    if resp.status_code == 204 or not resp.content:
        return resp.status_code, None
    try:
        return resp.status_code, resp.json()
    except ValueError:
        return resp.status_code, resp.text[:200]


def describe(data) -> str:
    """One line about a response's shape, without printing any record contents."""
    if isinstance(data, dict) and isinstance(data.get("items"), list):
        items = data["items"]
        total = data.get("totalItems", len(items))
        fields = ", ".join(items[0]) if items else "-"
        return f"{total} total, {len(items)} on this page; fields: {fields}"
    if isinstance(data, list):
        fields = ", ".join(data[0]) if data and isinstance(data[0], dict) else "-"
        return f"list of {len(data)}; fields: {fields}"
    if isinstance(data, dict):
        parts = []
        for key, value in data.items():
            parts.append(f"{key}[{len(value)}]" if isinstance(value, list) else key)
        line = "keys: " + ", ".join(parts)
        # For a response wrapping a list of records (e.g. appointments), show their fields too.
        for key, value in data.items():
            if isinstance(value, list) and value and isinstance(value[0], dict) and len(value) > 1:
                line += f"\n{'':<38}{key} fields: " + ", ".join(value[0])
                break
        return line
    return repr(data)


def checks(days: int) -> list:
    """(name, method, path, q, body) for each request to make."""
    now = datetime.now(timezone.utc)
    since = (now - timedelta(days=days)).isoformat(timespec="seconds")
    until = (now + timedelta(days=days)).isoformat(timespec="seconds")
    return [
        ("profile", "GET", "/api/web/profile/profile", None, None),
        ("dictionaries", "GET", "/api/web/dictionary/dictionaries", None, None),
        ("appointment_dictionaries", "GET", "/api/web/dictionary/appointment-dictionaries", None, None),
        # The calendar page's own search: appointments between two dates.
        ("appointments", "POST", "/api/web/appointment/appointments", None,
         {"start": since, "end": until, "tabularMode": True}),
        ("scheduled_call_quantity", "GET", "/api/web/scheduled-call/quantity", None, None),
    ]


def main() -> None:
    load_dotenv(PROJECT_ROOT / ".env")

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--base-url",
        default=os.getenv("BOOSTLINGO_BASE_URL") or DEFAULT_BASE_URL,
        help=f"site to sign in to (default: {DEFAULT_BASE_URL})",
    )
    parser.add_argument(
        "--save",
        action="store_true",
        help="also write each full response to output/boostlingo/",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=7,
        help="appointments from N days ago to N days ahead, calls from the last N days (default: 7)",
    )
    args = parser.parse_args()
    base_url = args.base_url.rstrip("/")

    email = os.getenv("BOOSTLINGO_EMAIL") or input("Boostlingo email: ").strip()
    password = os.getenv("BOOSTLINGO_PASSWORD") or getpass.getpass("Boostlingo password: ")

    print(f"Signing in to {base_url} as {email} ...")
    account = sign_in(base_url, email, password)
    token = account["token"]
    print("Signed in.")
    print(f"  userAccountId:    {account.get('userAccountId')}")
    print(f"  companyAccountId: {account.get('companyAccountId')}")
    print(f"  role:             {account.get('role')}")
    print(f"  token expires:    {account.get('expiresAt')}")

    out_dir = PROJECT_ROOT / "output" / "boostlingo"
    if args.save:
        out_dir.mkdir(parents=True, exist_ok=True)

    print()
    for name, method, path, q, body in checks(args.days):
        time.sleep(PAUSE)
        try:
            status, data = call(base_url, token, method, path, q, body)
        except requests.RequestException as exc:
            print(f"  {name:<24} error: {exc}")
            continue
        summary = describe(data) if status == 200 else str(data)[:200]
        print(f"  {name:<24} HTTP {status}  {summary}")
        if args.save and status == 200:
            (out_dir / f"{name}.json").write_text(json.dumps(data, indent=2), encoding="utf-8")

    if args.save:
        print(f"\nSaved full responses to {out_dir}")


if __name__ == "__main__":
    main()
