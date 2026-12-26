"""CLI helper to generate cryptographically strong API tokens for `.env`."""

from __future__ import annotations

import secrets


def generate_env_tokens() -> dict[str, str]:
    return {
        "JOBOS_API_ADMIN_TOKEN": secrets.token_urlsafe(32),
        "JOBOS_API_OPERATOR_TOKEN": secrets.token_urlsafe(32),
        "JOBOS_API_READ_TOKEN": secrets.token_urlsafe(32),
    }


def main() -> int:
    print("# Add these generated tokens to your local .env (never commit .env to git)")
    for key, val in generate_env_tokens().items():
        print(f"{key}={val}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
