"""Production server entrypoint serving FastAPI backend and compiled React SPA."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import uvicorn

ENGINE_DIR = Path(__file__).resolve().parent
WEB_DIST = ENGINE_DIR.parents[1] / "apps" / "web" / "dist"


def main() -> None:
    os.environ.setdefault("APP_ENV", "production")
    os.environ.setdefault("LOCAL_WORKSPACE_ENABLED", "true")
    os.environ.setdefault("SERVE_WEB_DIST", "true")
    os.environ.setdefault("SEED_DEMO_ACCOUNTS", "false")

    session_secret = os.getenv("LOCAL_SESSION_SECRET", "")
    hmac_secret = os.getenv("SERVICE_HMAC_SECRET", "")
    field_key = os.getenv("FIELD_ENCRYPTION_KEY", "")
    if not session_secret or session_secret.startswith("local-only") or len(session_secret) < 24:
        print(
            "ERROR: Set a strong LOCAL_SESSION_SECRET (>= 24 chars) before starting in production.",
            file=sys.stderr,
        )
        sys.exit(1)
    if not hmac_secret or hmac_secret.startswith("dev_"):
        print(
            "ERROR: Set a strong SERVICE_HMAC_SECRET before starting in production.",
            file=sys.stderr,
        )
        sys.exit(1)
    if not field_key or len(field_key.strip()) < 16 or field_key.strip().lower().startswith("0123456789abcdef"):
        print(
            "ERROR: Set a strong FIELD_ENCRYPTION_KEY (not the .env.example dev hex) before starting in production.",
            file=sys.stderr,
        )
        sys.exit(1)
    if os.getenv("SERVE_WEB_DIST", "").lower() in {"1", "true", "yes"} and not WEB_DIST.exists():
        print(
            "WARNING: apps/web/dist not found. Run `npm run build` first to serve the Web UI.",
            file=sys.stderr,
        )

    host = os.getenv("HOST", "0.0.0.0")
    port = int(os.getenv("PORT", "8000"))
    uvicorn.run("app.main:app", app_dir=str(ENGINE_DIR), host=host, port=port, proxy_headers=True)


if __name__ == "__main__":
    main()
