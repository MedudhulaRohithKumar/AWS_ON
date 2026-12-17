"""
Xenon Microservice FastAPI / Mangum Lambda Factory
==================================================
Builds isolated FastAPI applications for each of Xenon's 8 AWS Lambda
microservices while maintaining consistent security headers, CORS, sliding
session `X-Refreshed-Token` headers, and error envelopes.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Callable, Iterable, Optional

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

try:
    from mangum import Mangum  # type: ignore
except ImportError:
    Mangum = None

from middleware.security_middleware import SecurityHeadersMiddleware

logger = logging.getLogger(__name__)


def attach_sliding_refresh_middleware(app: FastAPI) -> None:
    @app.middleware("http")
    async def _sliding_token_header_middleware(request: Request, call_next):
        response = await call_next(request)
        refreshed = getattr(request.state, "refreshed_token", None)
        if refreshed and 200 <= response.status_code < 300:
            response.headers["X-Refreshed-Token"] = refreshed
        return response


def create_service_app(
    service_name: str,
    routers: Iterable[Any],
    *,
    description: str = "",
) -> FastAPI:
    enable_docs = os.environ.get("ENABLE_DOCS", "false").lower() in ("true", "1", "yes")
    app = FastAPI(
        title=f"Xenon — {service_name}",
        description=description or f"Xenon {service_name} Lambda microservice",
        version="3.0.0",
        docs_url="/api/docs" if enable_docs else None,
        redoc_url="/api/redoc" if enable_docs else None,
        openapi_url="/api/openapi.json" if enable_docs else None,
    )

    attach_sliding_refresh_middleware(app)
    app.add_middleware(SecurityHeadersMiddleware)

    raw_origins = os.environ.get("ALLOWED_ORIGINS", "*").strip()
    if raw_origins == "*":
        allowed_origins = ["*"]
        allow_credentials = False
    else:
        allowed_origins = [o.strip() for o in raw_origins.split(",") if o.strip()]
        allow_credentials = True

    app.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        allow_credentials=allow_credentials,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization", "X-Requested-With"],
        expose_headers=["X-Refreshed-Token", "X-Auth-Reason"],
    )

    @app.exception_handler(Exception)
    async def _global_exc_handler(request: Request, exc: Exception):
        logger.error("[%s] Unhandled error at %s %s: %s", service_name, request.method, request.url.path, exc, exc_info=True)
        return JSONResponse(
            status_code=500,
            content={"detail": "An internal server error occurred. Please contact the administrator."},
        )

    for r in routers:
        app.include_router(r)

    @app.get("/api/health")
    async def health():
        return {"status": "ok", "service": f"Xenon:{service_name}", "version": "3.0.0"}

    return app


def make_lambda_handler(
    app: FastAPI,
    pre_dispatch: Optional[Callable[[dict, Any], Optional[dict]]] = None,
):
    adapter = Mangum(app, lifespan="off") if Mangum is not None else None

    def _handler(event, context):
        if pre_dispatch is not None and isinstance(event, dict):
            handled = pre_dispatch(event, context)
            if handled is not None:
                return handled
        if adapter is None:
            raise RuntimeError("mangum package is required to invoke Lambda HTTP handler")
        return adapter(event, context)

    return _handler
