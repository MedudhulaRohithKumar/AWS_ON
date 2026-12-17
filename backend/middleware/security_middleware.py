"""
OpsPulse / CSR Security Middleware
==================================
Applies enterprise security headers, enforces Content Security Policy (CSP),
strips server fingerprinting headers, prevents clickjacking and MIME-sniffing,
and enforces request payload size limits.
"""

import json
import logging
import os
from typing import Set

logger = logging.getLogger(__name__)

# Headers that reveal server identity, framework, or runtime
SENSITIVE_HEADERS: Set[bytes] = {
    b"server",
    b"x-powered-by",
    b"x-runtime",
    b"x-aspnet-version",
    b"x-aspnetmvc-version",
    b"x-envoy-upstream-service-time",
}

# Maximum request payload size (5 MB)
MAX_CONTENT_LENGTH = 5 * 1024 * 1024

# Enterprise-grade Content Security Policy compatible with Tailwind Play CDN & Google Fonts
BASE_CSP_PREFIX = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' 'unsafe-eval' https://cdn.tailwindcss.com; "
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
    "font-src 'self' https://fonts.gstatic.com data:; "
    "img-src 'self' data: https:; "
    "connect-src 'self' https: http://localhost:* http://127.0.0.1:*; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self'"
)

# Granular Permissions Policy to disable unneeded browser hardware and tracking features
PERMISSIONS_POLICY = (
    "accelerometer=(), "
    "autoplay=(), "
    "camera=(), "
    "cross-origin-isolated=(), "
    "display-capture=(), "
    "encrypted-media=(), "
    "fullscreen=(self), "
    "geolocation=(), "
    "gyroscope=(), "
    "keyboard-map=(), "
    "magnetometer=(), "
    "microphone=(), "
    "midi=(), "
    "payment=(), "
    "picture-in-picture=(), "
    "publickey-credentials-get=(), "
    "screen-wake-lock=(), "
    "sync-xhr=(), "
    "usb=(), "
    "xr-spatial-tracking=()"
)


def _is_https_request(scope: dict, headers_dict: dict) -> bool:
    if scope.get("scheme") == "https":
        return True
    proto = headers_dict.get(b"x-forwarded-proto", b"").lower()
    return proto == b"https"


class SecurityHeadersMiddleware:
    """
    Pure ASGI middleware that intercepts all HTTP responses to:
    1. Strip information-leakage headers (Server, X-Powered-By).
    2. Inject robust security headers (CSP, conditional HSTS, X-Frame-Options, etc.).
    3. Disable client caching on sensitive /api/* endpoints.
    4. Protect against memory exhaustion / payload DoS.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        # 1. Payload size check
        headers_dict = dict(scope.get("headers", []))
        content_length_raw = headers_dict.get(b"content-length")
        if content_length_raw and content_length_raw.isdigit():
            if int(content_length_raw) > MAX_CONTENT_LENGTH:
                body = json.dumps({"detail": "Request payload exceeds 5MB limit."}).encode("utf-8")
                await send({
                    "type": "http.response.start",
                    "status": 413,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode("ascii")),
                        (b"connection", b"close"),
                    ],
                })
                await send({
                    "type": "http.response.body",
                    "body": body,
                })
                return

        path = scope.get("path", "")
        is_api = path.startswith("/api/")
        is_https = _is_https_request(scope, headers_dict)
        allow_iframe = (not is_https) or os.environ.get("ALLOW_IFRAME_PREVIEW", "").lower() in ("true", "1", "yes")

        csp_parts = [BASE_CSP_PREFIX]
        if not allow_iframe:
            csp_parts.append("frame-ancestors 'none'")
        if is_https:
            csp_parts.append("upgrade-insecure-requests")
        csp_policy = "; ".join(csp_parts)

        async def send_with_hardened_headers(message):
            if message["type"] == "http.response.start":
                existing_headers = message.get("headers", [])

                # Strip fingerprinting headers
                filtered = [
                    (k, v) for k, v in existing_headers
                    if k.lower() not in SENSITIVE_HEADERS
                ]

                # Security headers to enforce
                headers_to_add = [
                    (b"content-security-policy", csp_policy.encode("utf-8")),
                    (b"x-content-type-options", b"nosniff"),
                    (b"referrer-policy", b"strict-origin-when-cross-origin"),
                    (b"permissions-policy", PERMISSIONS_POLICY.encode("utf-8")),
                    (b"cross-origin-opener-policy", b"same-origin"),
                    (b"x-xss-protection", b"0"),
                ]

                if not allow_iframe:
                    headers_to_add.append((b"x-frame-options", b"DENY"))

                if is_https:
                    headers_to_add.append(
                        (b"strict-transport-security", b"max-age=31536000; includeSubDomains; preload")
                    )

                # Sensitive API responses must never be cached by CloudFront or browsers
                if is_api:
                    headers_to_add.extend([
                        (b"cross-origin-resource-policy", b"same-origin"),
                        (b"cache-control", b"no-store, no-cache, must-revalidate, private, max-age=0"),
                        (b"pragma", b"no-cache"),
                        (b"expires", b"0"),
                    ])

                existing_names = {k.lower() for k, _ in filtered}
                final_headers = filtered[:]

                for k, v in headers_to_add:
                    if k not in existing_names:
                        final_headers.append((k, v))
                    else:
                        final_headers = [(hk, hv) if hk.lower() != k else (k, v) for hk, hv in final_headers]

                message["headers"] = final_headers

            await send(message)

        await self.app(scope, receive, send_with_hardened_headers)
