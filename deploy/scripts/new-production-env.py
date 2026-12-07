#!/usr/bin/env python3
"""Write a fresh production settings file for the VM (SPEC-25 commit 3).

    python3 deploy/scripts/new-production-env.py --domain lanyard.example.com \\
        --openai-key-file .env > /tmp/production.env
    sops encrypt --input-type dotenv --output-type dotenv /tmp/production.env \\
        > deploy/env/production.sops.env && rm /tmp/production.env

Every key in .env.example appears once. Each dummy secret (a `local-...` or `...dummy...` value)
gets a fresh random value of the right shape; public addresses point at the domain; the rest keep
.env.example's safe defaults. Standard library only. The output holds live secrets: write it
outside the repository and encrypt it straight away (deploy/README.md, "Configuration").
"""

from __future__ import annotations

import argparse
import base64
import secrets
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

# Generated with a specific shape, or taken from elsewhere.
SPECIAL = {
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "LUMIO_SHEET_ID",
    "FAKE_ORBIT_TOKEN",
    "LANYARD_SECRET_ORBIT_MCP",
    "LANGFUSE_PUBLIC_KEY",
    "LANGFUSE_SECRET_KEY",
    "LANGFUSE_ENCRYPTION_KEY",
    "ADMIN_BASIC_AUTH_HASH",
    "LANYARD_SECRET_GOOGLE_OAUTH_CLIENT",
    "LANYARD_SECRET_MAILBOX_TOKEN_KEY",
    "LANYARD_SECRET_MCP_TOKEN_KEY",
}


def read_example(path: Path) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        pairs.append((key.strip(), value.strip()))
    return pairs


def read_value(path: Path, key: str) -> str:
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith(f"{key}="):
            return line.split("=", 1)[1].strip()
    return ""


def token(length: int = 32) -> str:
    """URL-safe, no characters that need quoting in a dotenv file."""
    return secrets.token_urlsafe(length)[:length]


def bcrypt_b64(password: str) -> str:
    """Caddy's basic_auth hash, base64-encoded (no `$` for Compose to interpolate)."""
    if shutil.which("caddy"):
        command = ["caddy", "hash-password", "--plaintext", password]
    elif shutil.which("docker"):
        command = [
            "docker", "run", "--rm", "caddy:2.11.9-alpine",
            "caddy", "hash-password", "--plaintext", password,
        ]  # fmt: skip
    else:
        sys.exit("need caddy or docker to hash the admin password")
    # The command is fixed above; only the generated password is an argument.
    hashed = subprocess.run(  # noqa: S603
        command, check=True, capture_output=True, text=True
    ).stdout.strip()
    return base64.b64encode(hashed.encode()).decode()


def is_dummy(key: str, value: str) -> bool:
    secretish = any(word in key for word in ("PASSWORD", "SECRET", "KEY", "TOKEN", "SALT"))
    return secretish and (value.startswith("local-") or "dummy" in value)


def build(domain: str, openai_key: str, example: list[tuple[str, str]]) -> dict[str, str]:
    env = dict(example)
    for key, value in example:
        if key not in SPECIAL and is_dummy(key, value):
            env[key] = token(32)

    # Staff logins: the two production users (`seed --profile bootstrap`, SPEC-31) and the demo
    # ones for a test stack. Long enough for the seed's check, short enough to type. Set
    # PROD_ADMIN_EMAIL/_NAME and PROD_LEAD_EMAIL/_NAME to the real people before the first seed.
    for key in [
        k
        for k in env
        if (k.startswith("DEMO_") or k.startswith("PROD_")) and k.endswith("_PASSWORD")
    ]:
        env[key] = token(20)

    orbit = token(40)
    env.update(
        {
            "OPENAI_API_KEY": openai_key,
            "ANTHROPIC_API_KEY": "",
            "FAKE_ORBIT_TOKEN": orbit,
            "LANYARD_SECRET_ORBIT_MCP": orbit,
            "LANGFUSE_PUBLIC_KEY": f"pk-lf-{uuid.uuid4()}",
            "LANGFUSE_SECRET_KEY": f"sk-lf-{uuid.uuid4()}",
            "LANGFUSE_ENCRYPTION_KEY": secrets.token_hex(32),
            # Settings → Email (SPEC-28): the refresh token is sealed under 32 random bytes. The
            # OAuth client's secret comes from Google Cloud; the operator adds it with the client ID
            # (deploy/README.md, "Connect a mailbox").
            "LANYARD_SECRET_MAILBOX_TOKEN_KEY": base64.b64encode(secrets.token_bytes(32)).decode(),
            "LANYARD_SECRET_GOOGLE_OAUTH_CLIENT": "",
            # Open MCP (SPEC-32): what an admin pastes for a connection, and OAuth tokens, are
            # sealed under 32 random bytes. The example key is refused in production.
            "LANYARD_SECRET_MCP_TOKEN_KEY": base64.b64encode(secrets.token_bytes(32)).decode(),
        }
    )

    # Where things live.
    trace = env.get("TRACE_URL_TEMPLATE", "")
    env.update(
        {
            "LANYARD_ENVIRONMENT": "production",
            "LANYARD_DOMAIN": domain,
            "API_PUBLIC_URL": f"https://api.{domain}",
            "S3_PUBLIC_ENDPOINT": f"https://files.{domain}",
            "S3_ALLOWED_ORIGINS": f"https://{domain}",
            "SIGNOFF_BASE_URL": f"https://{domain}",
            "GMAIL_PUSH_AUDIENCE": f"https://api.{domain}/v1/webhooks/email",
            # Google's redirect lands on the web origin; Caddy sends /v1 there to the API.
            "GOOGLE_OAUTH_REDIRECT_URI": f"https://{domain}/v1/admin/mailbox/oauth/callback",
            "ACTIONS_MESSAGE_ID_DOMAIN": domain,
            "MCP_SERVER_ALLOWED_HOSTS": (
                f"localhost:*,127.0.0.1:*,mcp-server:*,api.{domain},api.{domain}:*"
            ),
            "LANGFUSE_PUBLIC_URL": f"https://langfuse.{domain}",
            "LANGFUSE_BASE_URL": f"https://langfuse.{domain}",
            "LANGFUSE_INIT_USER_EMAIL": f"admin@{domain}",
            "GRAFANA_PUBLIC_URL": f"https://grafana.{domain}",
            "TRACE_URL_TEMPLATE": trace.replace(
                "http://localhost:3301", f"https://grafana.{domain}"
            ),
            "COOKIE_SECURE": "true",
        }
    )

    # The database UI and the admin gate in front of the operator tools (R25-5).
    admin_password = token(24)
    env.update(
        {
            "POSTGRES_READONLY_USER": "lanyard_readonly",
            "POSTGRES_READONLY_PASSWORD": token(32),
            "LANGFUSE_DB_READONLY_PASSWORD": token(32),
            "PGADMIN_DEFAULT_EMAIL": f"admin@{domain}",
            "PGADMIN_DEFAULT_PASSWORD": token(24),
            "ADMIN_BASIC_AUTH_USER": "lanyard",
            "ADMIN_BASIC_AUTH_PASSWORD": admin_password,
            "ADMIN_BASIC_AUTH_HASH": bcrypt_b64(admin_password),
            "ADMIN_ALLOWED_IPS": "0.0.0.0/0 ::/0",
        }
    )
    return env


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--domain", required=True, help="e.g. lanyard.example.com")
    parser.add_argument(
        "--openai-key-file", type=Path, help="a dotenv file holding OPENAI_API_KEY (e.g. .env)"
    )
    parser.add_argument("--example", type=Path, default=REPO / ".env.example")
    args = parser.parse_args()

    openai_key = read_value(args.openai_key_file, "OPENAI_API_KEY") if args.openai_key_file else ""
    if not openai_key.startswith("sk-"):
        print("warning: no OpenAI key; the agent and ingestion will not run", file=sys.stderr)

    env = build(args.domain, openai_key, read_example(args.example))
    for key, value in env.items():
        quoted = len(value) >= 2 and value[0] == value[-1] == '"' and '"' not in value[1:-1]
        if "\n" in value or "'" in value or ('"' in value and not quoted):
            sys.exit(f"{key}: unsupported quoting; fix .env.example")
        if " " in value and not quoted:
            value = f'"{value}"'
        print(f"{key}={value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
