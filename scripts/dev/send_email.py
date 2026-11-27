"""Post a sample email to the local webhook (SPEC-06 commit 5): `make send-email FILE=...`.

FILE is either a raw email (`.eml`), sent as is, or one or more documents (comma-separated),
attached to a new email. The request is signed like the test adapter expects (HMAC-SHA256 over
`<timestamp>.<body>`), so it only works with EMAIL_MODE=test.

    make send-email FILE=data/samples/kasun.pdf
    make send-email FILE=a.pdf,b.jpg FROM=priya.nair@example.test SUBJECT="My documents"
    make send-email FILE=reply.eml

Settings come from the environment (`make` loads .env and .env.example): API_PUBLIC_URL,
WEBHOOK_HMAC_SECRET, GMAIL_MAILBOX and DEMO_KASUN_EMAIL.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import mimetypes
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid
from pathlib import Path
from urllib.parse import urlparse


def build_email(files: list[Path], sender: str, recipient: str, subject: str, body: str) -> bytes:
    """A new email with every file attached, as raw RFC 5322 bytes."""
    message = EmailMessage()
    message["From"] = sender
    message["To"] = recipient
    message["Subject"] = subject
    message["Date"] = format_datetime(datetime.now().astimezone())
    message["Message-ID"] = make_msgid(domain="lanyard.local")
    message.set_content(body)
    for path in files:
        content_type, _ = mimetypes.guess_type(path.name)
        maintype, _, subtype = (content_type or "application/octet-stream").partition("/")
        message.add_attachment(
            path.read_bytes(), maintype=maintype, subtype=subtype, filename=path.name
        )
    return message.as_bytes()


def signed_request(url: str, secret: str, raw: bytes) -> urllib.request.Request:
    body = json.dumps({"raw": base64.b64encode(raw).decode("ascii")}).encode("utf-8")
    timestamp = int(time.time())
    digest = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
    return urllib.request.Request(  # noqa: S310 - the URL is checked to be http(s) below
        url,
        data=body,
        method="POST",
        headers={
            "content-type": "application/json",
            "x-lanyard-timestamp": str(timestamp),
            "x-lanyard-signature": f"v1={digest}",
        },
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="make send-email", description=__doc__.splitlines()[0])
    parser.add_argument("file", help="an .eml file, or documents to attach (comma-separated)")
    parser.add_argument("--from", dest="sender", default=os.environ.get("DEMO_KASUN_EMAIL"))
    parser.add_argument("--to", default=os.environ.get("GMAIL_MAILBOX", "compliance@example.test"))
    parser.add_argument("--subject", default="My onboarding documents")
    parser.add_argument("--body", default="Hello, please find my documents attached. Thank you.")
    parser.add_argument(
        "--url", default=os.environ.get("API_PUBLIC_URL", "http://localhost:4000").rstrip("/")
    )
    args = parser.parse_args(argv)

    if os.environ.get("EMAIL_MODE", "test") != "test":
        print("send-email needs EMAIL_MODE=test (the signed test webhook)", file=sys.stderr)
        return 2
    secret = os.environ.get("WEBHOOK_HMAC_SECRET", "")
    if len(secret) < 16:
        print("WEBHOOK_HMAC_SECRET is not set", file=sys.stderr)
        return 2
    endpoint = f"{args.url}/v1/webhooks/email"
    if urlparse(endpoint).scheme not in {"http", "https"}:
        print("the API URL must be http or https", file=sys.stderr)
        return 2

    paths = [Path(item.strip()) for item in args.file.split(",") if item.strip()]
    missing = [str(path) for path in paths if not path.is_file()]
    if missing:
        print(f"no such file: {', '.join(missing)}", file=sys.stderr)
        return 2
    if len(paths) == 1 and paths[0].suffix.lower() == ".eml":
        raw = paths[0].read_bytes()
    else:
        sender = args.sender or "kasun.perera@example.test"
        raw = build_email(paths, sender, args.to, args.subject, args.body)

    try:
        with urllib.request.urlopen(signed_request(endpoint, secret, raw), timeout=60) as response:  # noqa: S310
            print(f"{response.status} {response.read().decode()}")
    except urllib.error.HTTPError as error:
        print(f"{error.code} {error.read().decode()}", file=sys.stderr)
        return 1
    except urllib.error.URLError as error:
        print(f"could not reach {endpoint}: {error.reason} (is the API running?)", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
