"""Write infra/langfuse/.env: random secrets, the project's API keys and the first user's password.

Run once before the first `docker compose -f infra/langfuse/docker-compose.yml up -d`. An existing
.env is left alone, because the volumes keep the passwords they were created with.

It prints the REACHLOOP_LANGFUSE_* lines for the backend's .env, and where to sign in.
Standard library only.
"""

from __future__ import annotations

import secrets
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ENV_FILE = HERE / ".env"


def main() -> int:
    if ENV_FILE.exists():
        print(f"{ENV_FILE} exists; not overwriting it (the volumes keep the old passwords).")
        print("To start over: docker compose -f infra/langfuse/docker-compose.yml down -v, then delete it.")
        return 1
    public_key = f"pk-lf-{secrets.token_hex(16)}"
    secret_key = f"sk-lf-{secrets.token_hex(24)}"
    password = secrets.token_urlsafe(18)
    values = {
        "POSTGRES_PASSWORD": secrets.token_hex(16),
        "SALT": secrets.token_hex(16),
        "ENCRYPTION_KEY": secrets.token_hex(32),
        "NEXTAUTH_SECRET": secrets.token_hex(32),
        "CLICKHOUSE_PASSWORD": secrets.token_hex(16),
        "REDIS_AUTH": secrets.token_hex(16),
        "MINIO_ROOT_PASSWORD": secrets.token_hex(16),
        "LANGFUSE_INIT_PROJECT_PUBLIC_KEY": public_key,
        "LANGFUSE_INIT_PROJECT_SECRET_KEY": secret_key,
        "LANGFUSE_INIT_USER_EMAIL": "admin@reachloop.local",
        "LANGFUSE_INIT_USER_PASSWORD": password,
    }
    ENV_FILE.write_text(
        "# Written by make_env.py. Secrets: never commit this file.\n"
        + "".join(f"{key}={value}\n" for key, value in values.items()),
        encoding="utf-8",
    )
    print(f"Wrote {ENV_FILE}\n")
    print("Add these to the backend's .env (the repository root .env):\n")
    print("REACHLOOP_LANGFUSE_BASE_URL=http://localhost:3000")
    print(f"REACHLOOP_LANGFUSE_PUBLIC_KEY={public_key}")
    print(f"REACHLOOP_LANGFUSE_SECRET_KEY={secret_key}")
    print("\nSign in at http://localhost:3000 as admin@reachloop.local; the password is in that file.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
