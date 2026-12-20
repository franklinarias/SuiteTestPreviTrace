"""Security utilities: path traversal guard, security headers, URL validation, and optional token auth."""

from __future__ import annotations

import hmac
import os
from pathlib import Path
from urllib.parse import urlparse

from fastapi import HTTPException, Request, Response
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint

from stress.settings import PROJECT_ROOT

ENV_FILE = PROJECT_ROOT / ".env"
AUTH_COOKIE_NAME = "pt_console_auth"

CSP_POLICY = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "font-src 'self'; "
    "frame-ancestors 'none'"
)

ALLOWED_ARTIFACT_EXTENSIONS: tuple[str, ...] = (".json", ".csv", ".jsonl", ".html")


def read_dotenv_dict(env_file: Path | None = None) -> dict[str, str]:
    """Parse key=value pairs from .env without mutating os.environ."""
    target = env_file or ENV_FILE
    out: dict[str, str] = {}
    if not target.is_file():
        return out
    for raw in target.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def get_configured_auth_token() -> str:
    """Return CONSOLE_AUTH_TOKEN from environment or .env (empty string means auth disabled)."""
    env_val = os.environ.get("CONSOLE_AUTH_TOKEN", "").strip()
    if env_val:
        return env_val
    return read_dotenv_dict().get("CONSOLE_AUTH_TOKEN", "").strip()


def verify_token(provided: str, expected: str) -> bool:
    if not provided or not expected:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


def is_request_authenticated(request: Request) -> bool:
    """Check whether the incoming request is authenticated when CONSOLE_AUTH_TOKEN is enabled."""
    expected = get_configured_auth_token()
    if not expected:
        return True

    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        token = auth_header[len("Bearer ") :].strip()
        if verify_token(token, expected):
            return True

    cookie_token = request.cookies.get(AUTH_COOKIE_NAME, "").strip()
    return bool(cookie_token and verify_token(cookie_token, expected))


def safe_resolve_under(
    base_dir: Path,
    rel_path: str,
    *,
    allowed_extensions: tuple[str, ...] | None = None,
    allow_base: bool = False,
) -> Path:
    """Resolve `rel_path` strictly inside `base_dir`, blocking traversal and disallowed extensions."""
    if not rel_path or "\x00" in rel_path:
        raise HTTPException(status_code=400, detail="Ruta inválida.")

    base = base_dir.resolve()
    target = (base / rel_path).resolve()

    if allow_base and target == base:
        return target

    if not str(target).startswith(str(base) + os.sep):
        raise HTTPException(status_code=400, detail="Ruta fuera del directorio permitido.")

    if allowed_extensions is not None and target.suffix.lower() not in allowed_extensions:
        raise HTTPException(status_code=400, detail="Extensión de archivo no permitida.")

    return target


def validate_health_check_url(target_url: str) -> str:
    """Validate that a health check target uses http or https with a valid hostname."""
    cleaned = (target_url or "").strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise HTTPException(status_code=400, detail="URL inválida: debe usar esquema http:// o https:// con host.")
    return cleaned.rstrip("/")


class SecurityHeadersAndAuthMiddleware(BaseHTTPMiddleware):
    """Applies strict HTTP security headers and optional Bearer/Cookie authentication on /api/*."""

    PUBLIC_API_PATHS = frozenset({"/api/auth/status", "/api/auth/login", "/api/auth/logout"})

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        path = request.url.path
        if path.startswith("/api/") and path not in self.PUBLIC_API_PATHS:
            if not is_request_authenticated(request):
                resp = Response(
                    content='{"detail":"Autenticación requerida (CONSOLE_AUTH_TOKEN)."}',
                    status_code=401,
                    media_type="application/json",
                )
                self._apply_headers(resp)
                return resp

        response = await call_next(request)
        self._apply_headers(response)
        return response

    @staticmethod
    def _apply_headers(response: Response) -> None:
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        # Do not override CSP if an endpoint set a specific policy, otherwise enforce default CSP
        if "Content-Security-Policy" not in response.headers:
            response.headers["Content-Security-Policy"] = CSP_POLICY
