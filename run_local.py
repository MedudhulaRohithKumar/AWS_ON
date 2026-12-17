"""
Cross-platform local runner for the full Xenon FastAPI application.

Usage:
    pip install -r backend/requirements.txt
    python run_local.py
"""

from __future__ import annotations

import os
from pathlib import Path
import sys


def main() -> None:
    root_dir = Path(__file__).resolve().parent
    backend_dir = root_dir / "backend"

    if str(backend_dir) not in sys.path:
        sys.path.insert(0, str(backend_dir))
    os.chdir(backend_dir)

    os.environ.setdefault("STORAGE_MODE", "local")
    os.environ.setdefault("ENABLE_DEMO_MODE", "true")
    os.environ.setdefault("SEED_DEMO_DATA", "true")
    os.environ.setdefault("ALLOWED_ORIGINS", "*")
    os.environ.setdefault("AWS_REGION", "ap-south-1")
    os.environ.setdefault("JWT_SECRET", "xenon-local-dev-secret-change-in-prod-32c")

    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8000"))

    try:
        import uvicorn
    except ImportError:
        print(
            "Missing dependencies. Install them first with:\n"
            "  pip install -r backend/requirements.txt",
            file=sys.stderr,
        )
        raise SystemExit(1)

    print(f"Starting full Xenon FastAPI app on http://127.0.0.1:{port} (STORAGE_MODE={os.environ['STORAGE_MODE']})")
    uvicorn.run(
        "main:app",
        host=host,
        port=port,
        app_dir=str(backend_dir),
        reload=True,
    )


if __name__ == "__main__":
    main()
