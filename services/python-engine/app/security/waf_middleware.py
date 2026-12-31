"""Edge L7 Web Application Firewall (WAF), PDF active-content scanner, and security header middleware."""

from __future__ import annotations

from collections import defaultdict, deque
from datetime import datetime, timezone
import ipaddress
import json
import os
import re
import threading
import time
from typing import Any
from urllib.parse import unquote
import uuid

from fastapi import HTTPException, Request, Response
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint

__all__ = [
    "BankIntelWAFMiddleware",
    "get_recent_waf_events",
    "inspect_pdf_upload",
    "resolve_client_ip",
]

MAX_PDF_BYTES = 25 * 1024 * 1024
MAX_JSON_INSPECT_BYTES = 2 * 1024 * 1024
MAX_JSON_STRINGS = 4000
MAX_WAF_EVENTS = 200

_CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; "
    "font-src 'self' data:; "
    "object-src 'none'; "
    "frame-ancestors 'none'; "
    "base-uri 'self'; "
    "form-action 'self'"
)

_PDF_CRITICAL_PATTERNS: tuple[tuple[str, re.Pattern[bytes]], ...] = (
    ("/JavaScript", re.compile(rb"/JavaScript(?![A-Za-z0-9_])")),
    ("/JS", re.compile(rb"/JS(?![A-Za-z0-9_])")),
    ("/Launch", re.compile(rb"/Launch(?![A-Za-z0-9_])")),
)

_PDF_WARNING_PATTERNS: tuple[tuple[str, re.Pattern[bytes]], ...] = (
    ("/OpenAction", re.compile(rb"/OpenAction(?![A-Za-z0-9_])")),
    ("/AA", re.compile(rb"/AA(?![A-Za-z0-9_])")),
    ("/RichMedia", re.compile(rb"/RichMedia(?![A-Za-z0-9_])")),
    ("/EmbeddedFiles", re.compile(rb"/EmbeddedFiles(?![A-Za-z0-9_])")),
)

# Common L7 signatures applied across URL paths, query parameters, headers, and JSON payloads.
_COMMON_WAF_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("WAF-SQLI-001", re.compile(r"(?i)\bunion\s+(?:all\s+)?select\b")),
    (
        "WAF-SQLI-002",
        re.compile(
            r"(?i)(?:(?:'|\"|`)\s*(?:or|and)\s+(?:\d+\s*=\s*\d+|'[^']*'\s*=\s*'[^']*'?|\"[^\"]*\"\s*=\s*\"[^\"]*\"?|true\b)|\bor\s+1\s*=\s*1\b)"
        ),
    ),
    (
        "WAF-SQLI-003",
        re.compile(r"(?i)\b(?:sleep|benchmark|pg_sleep|waitfor\s+delay)\s*\("),
    ),
    (
        "WAF-SQLI-004",
        re.compile(
            r"(?i);\s*(?:drop|truncate|alter|delete|insert|update|exec(?:ute)?)\s+(?:table|database|schema|from|into)\b"
        ),
    ),
    (
        "WAF-SQLI-005",
        re.compile(r"(?i)(?:'|\"|;|\))\s*--(?:\s|$)"),
    ),
    ("WAF-XSS-001", re.compile(r"(?i)<\s*/?\s*script\b")),
    (
        "WAF-XSS-002",
        re.compile(
            r"(?i)\bon(?:error|load|click|mouseover|focus|blur|submit|change|input|keydown|keyup|toggle|animationstart)\s*="
        ),
    ),
    (
        "WAF-XSS-003",
        re.compile(
            r"(?i)(?:javascript\s*:|vbscript\s*:|data\s*:\s*text/html|<\s*(?:iframe|object|embed)\b|<\s*svg\b[^>]*\bon\w+\s*=)"
        ),
    ),
    (
        "WAF-TRAV-001",
        re.compile(
            r"(?i)(?:\.\./|\.\.\\|%2e%2e%2f|%2e%2e/|%2e%2e\\|%2e%2e%5c|\.\.%2f|\.\.%5c)"
        ),
    ),
    (
        "WAF-TRAV-002",
        re.compile(
            r"(?i)(?:/etc/(?:passwd|shadow|hosts|group)|\\windows\\win\.ini|/proc/self/environ)"
        ),
    ),
    ("WAF-CMDI-001", re.compile(r"(?:\$\([^)]+\)|`[^`]+`)")),
    (
        "WAF-CMDI-002",
        re.compile(
            r"(?i)(?:;|\|\||&&|\|)\s*(?:cat|ls|dir|id|whoami|uname|pwd|curl|wget|nc|netcat|bash|sh|zsh|cmd|powershell|python|perl|ruby|php)\b"
        ),
    ),
)

# Extra SQL comment / inline comment checks applied outside free-form financial narration JSON bodies.
_STRICT_SQLI_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("WAF-SQLI-006", re.compile(r"(?i)(?:\s--\s*$|/\*.*?\*/)")),
)

_SAFE_HEADER_NAMES = frozenset(
    {
        "host",
        "connection",
        "content-length",
        "content-type",
        "accept",
        "accept-encoding",
        "accept-language",
        "authorization",
        "origin",
        "cache-control",
        "pragma",
        "upgrade-insecure-requests",
        "x-requested-with",
        "x-mfa-code",
        "x-service-token",
        "x-service-timestamp",
        "x-forwarded-for",
        "x-forwarded-proto",
        "x-forwarded-port",
        "x-real-ip",
    }
)

_FINANCIAL_BODY_EXEMPT_RE = re.compile(
    r"^/(?:analyze|report|chatbot|bank-profile-pdf|local/analyses|local/statements/[^/]+/(?:transactions|analyze))/?$"
)

_STATE_LOCK = threading.Lock()
_WAF_EVENTS: deque[dict[str, Any]] = deque(maxlen=MAX_WAF_EVENTS)
_RATE_BUCKETS: dict[str, deque[float]] = defaultdict(deque)


def _env_flag_enabled(name: str, default: bool = True) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off"}


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if not raw:
        return default
    try:
        value = int(raw)
        return value if value > 0 else default
    except ValueError:
        return default


def _parse_trusted_proxy_cidrs() -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    raw = os.getenv("TRUSTED_PROXY_CIDRS", "127.0.0.1/32,10.0.0.0/8")
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for item in raw.split(","):
        cidr = item.strip()
        if not cidr:
            continue
        try:
            networks.append(ipaddress.ip_network(cidr, strict=False))
        except ValueError:
            continue
    return networks


def _ip_in_networks(
    ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address,
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network],
) -> bool:
    return any(ip_obj in net for net in networks)


def resolve_client_ip(request: Request) -> str:
    """Resolve the client IP, honoring X-Forwarded-For only from trusted proxy CIDRs."""
    peer_ip = request.client.host if request.client and request.client.host else ""
    if not peer_ip:
        return "unknown"

    try:
        peer_obj = ipaddress.ip_address(peer_ip)
    except ValueError:
        return peer_ip

    trusted_nets = _parse_trusted_proxy_cidrs()
    if not _ip_in_networks(peer_obj, trusted_nets):
        return peer_ip

    xff = request.headers.get("x-forwarded-for", "")
    if not xff:
        return peer_ip

    parsed_hops: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for part in xff.split(","):
        candidate = part.strip()
        if not candidate:
            continue
        try:
            parsed_hops.append(ipaddress.ip_address(candidate))
        except ValueError:
            continue

    if not parsed_hops:
        return peer_ip

    # Walk right-to-left so spoofed leftmost XFF entries cannot bypass trusted proxy hops.
    for hop in reversed(parsed_hops):
        if not _ip_in_networks(hop, trusted_nets):
            return str(hop)
    return str(parsed_hops[0])


def inspect_pdf_upload(content: bytes, filename: str | None) -> list[str]:
    """Validate uploaded PDF metadata, size, magic header, and active/dangerous structures."""
    if filename is not None:
        lowered_name = filename.lower()
        if (
            "\x00" in filename
            or ".." in filename
            or "/" in filename
            or "\\" in filename
            or "%2e" in lowered_name
            or "%2f" in lowered_name
            or "%5c" in lowered_name
            or any(ord(ch) < 32 for ch in filename)
        ):
            raise HTTPException(
                status_code=400,
                detail="Invalid filename: path traversal or unsafe characters detected",
            )

    if len(content) > MAX_PDF_BYTES:
        raise HTTPException(status_code=413, detail="File exceeds 25 MB limit")

    if not content.startswith(b"%PDF-"):
        raise HTTPException(
            status_code=400,
            detail="Invalid PDF file: missing %PDF- magic bytes",
        )

    findings: list[str] = []
    critical_found = False

    for token, pattern in _PDF_CRITICAL_PATTERNS:
        if pattern.search(content):
            findings.append(token)
            critical_found = True

    for token, pattern in _PDF_WARNING_PATTERNS:
        if pattern.search(content):
            findings.append(token)

    if critical_found and _env_flag_enabled("BLOCK_ACTIVE_PDF_CONTENT", default=True):
        raise HTTPException(
            status_code=400,
            detail="Rejected potentially unsafe active content in PDF",
        )

    return findings


def get_recent_waf_events() -> list[dict[str, Any]]:
    """Return a snapshot of the most recent blocked WAF events (up to 200)."""
    with _STATE_LOCK:
        return list(_WAF_EVENTS)


def _record_waf_event(
    *,
    rule_id: str,
    client_ip: str,
    method: str,
    path: str,
    request_id: str,
    status_code: int,
) -> None:
    event = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "rule_id": rule_id,
        "client_ip": client_ip,
        "method": method,
        "path": path,
        "request_id": request_id,
        "status_code": status_code,
    }
    with _STATE_LOCK:
        _WAF_EVENTS.append(event)


def _decode_variants(value: str) -> tuple[str, ...]:
    once = unquote(value)
    twice = unquote(once)
    if twice != once:
        return (value, once, twice)
    if once != value:
        return (value, once)
    return (value,)


def _match_rules(
    value: str,
    rules: tuple[tuple[str, re.Pattern[str]], ...],
) -> str | None:
    for candidate in _decode_variants(value):
        for rule_id, pattern in rules:
            if pattern.search(candidate):
                return rule_id
    return None


def _extract_json_strings(data: Any) -> list[str]:
    strings: list[str] = []
    stack: list[Any] = [data]
    while stack and len(strings) < MAX_JSON_STRINGS:
        current = stack.pop()
        if isinstance(current, str):
            if current:
                strings.append(current)
        elif isinstance(current, dict):
            for key, val in current.items():
                if isinstance(key, str) and key:
                    strings.append(key)
                stack.append(val)
        elif isinstance(current, list):
            stack.extend(current)
    return strings


def _apply_security_headers(request: Request, response: Response, request_id: str) -> None:
    response.headers["X-Request-ID"] = request_id
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    response.headers["Content-Security-Policy"] = _CONTENT_SECURITY_POLICY

    forwarded_proto = request.headers.get("x-forwarded-proto", "").strip().lower()
    is_prod = os.getenv("APP_ENV", "").strip().lower() == "production"
    if forwarded_proto == "https" or request.url.scheme == "https" or is_prod:
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"

    if request.url.path.startswith("/local") and "Cache-Control" not in response.headers:
        response.headers["Cache-Control"] = "no-store"


def _waf_block_response(
    request: Request,
    *,
    status_code: int,
    detail: str,
    rule_id: str,
    request_id: str,
    extra_headers: dict[str, str] | None = None,
) -> JSONResponse:
    response = JSONResponse(
        status_code=status_code,
        content={
            "detail": detail,
            "rule_id": rule_id,
            "request_id": request_id,
        },
        headers=extra_headers,
    )
    _apply_security_headers(request, response, request_id)
    return response


def _check_rate_limit(client_ip: str, path: str) -> tuple[str, int] | None:
    if not _env_flag_enabled("WAF_RATE_LIMIT_ENABLED", default=True):
        return None

    checks: list[tuple[str, str, int, int]] = []
    if path.startswith("/local/login") or path.startswith("/local/activate-license") or path.startswith("/local/license/activate"):
        checks.append(
            ("WAF-RL-AUTH", f"auth:{client_ip}", _env_int("WAF_RATE_LIMIT_LOGIN", 30), 60)
        )
    elif path.startswith("/local/enquiry"):
        checks.append(
            ("WAF-RL-ENQUIRY", f"enquiry:{client_ip}", _env_int("WAF_RATE_LIMIT_ENQUIRY", 15), 300)
        )
    elif path.startswith("/local/statements/upload") or path == "/extract":
        checks.append(
            ("WAF-RL-UPLOAD", f"upload:{client_ip}", _env_int("WAF_RATE_LIMIT_UPLOAD", 30), 60)
        )

    checks.append(
        ("WAF-RL-IP", f"ip:{client_ip}", _env_int("WAF_RATE_LIMIT_PER_IP", 1000), 60)
    )

    now = time.monotonic()
    with _STATE_LOCK:
        for rule_id, bucket_key, limit, window_seconds in checks:
            bucket = _RATE_BUCKETS[bucket_key]
            cutoff = now - window_seconds
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= limit:
                retry_after = max(1, int(window_seconds - (now - bucket[0])) + 1)
                return (rule_id, retry_after)
            bucket.append(now)

        # Periodically prune stale buckets to keep memory bounded.
        if len(_RATE_BUCKETS) > 10000:
            stale = [k for k, q in _RATE_BUCKETS.items() if not q or q[-1] < now - 600]
            for k in stale:
                del _RATE_BUCKETS[k]
    return None


class BankIntelWAFMiddleware(BaseHTTPMiddleware):
    """Edge L7 WAF middleware providing request correlation, headers, rate limits, and payload inspection."""

    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        path = request.url.path
        if path == "/health" and request.method in {"GET", "HEAD"}:
            request_id = str(uuid.uuid4())
            request.state.request_id = request_id
            response = await call_next(request)
            _apply_security_headers(request, response, request_id)
            return response

        request_id = str(uuid.uuid4())
        request.state.request_id = request_id
        client_ip = resolve_client_ip(request)

        rate_hit = _check_rate_limit(client_ip, path)
        if rate_hit is not None:
            rule_id, retry_after = rate_hit
            _record_waf_event(
                rule_id=rule_id,
                client_ip=client_ip,
                method=request.method,
                path=path,
                request_id=request_id,
                status_code=429,
            )
            return _waf_block_response(
                request,
                status_code=429,
                detail="Rate limit exceeded",
                rule_id=rule_id,
                request_id=request_id,
                extra_headers={"Retry-After": str(retry_after)},
            )

        if _env_flag_enabled("WAF_ENABLED", default=True):
            rule_id = await self._inspect_request(request)
            if rule_id is not None:
                _record_waf_event(
                    rule_id=rule_id,
                    client_ip=client_ip,
                    method=request.method,
                    path=path,
                    request_id=request_id,
                    status_code=403,
                )
                return _waf_block_response(
                    request,
                    status_code=403,
                    detail="Blocked by BankIntel WAF",
                    rule_id=rule_id,
                    request_id=request_id,
                )

        response = await call_next(request)
        _apply_security_headers(request, response, request_id)
        return response

    async def _inspect_request(self, request: Request) -> str | None:
        strict_rules = _COMMON_WAF_RULES + _STRICT_SQLI_RULES

        # Inspect URL path (raw scope path + parsed path).
        raw_path = request.scope.get("raw_path")
        path_candidates = [request.url.path]
        if isinstance(raw_path, bytes) and raw_path:
            path_candidates.append(raw_path.decode("latin-1", errors="ignore"))
        for candidate in path_candidates:
            hit = _match_rules(candidate, strict_rules)
            if hit:
                return hit

        # Inspect query string and individual query parameters.
        if request.url.query:
            hit = _match_rules(request.url.query, strict_rules)
            if hit:
                return hit
        for key, val in request.query_params.multi_items():
            for item in (key, val):
                hit = _match_rules(item, strict_rules)
                if hit:
                    return hit

        # Inspect suspicious / non-standard request headers.
        for header_name, header_val in request.headers.items():
            lower_name = header_name.lower()
            if lower_name in _SAFE_HEADER_NAMES or lower_name.startswith("sec-"):
                continue
            hit = _match_rules(header_val, strict_rules)
            if hit:
                return hit

        # Inspect JSON body fields on non-multipart write requests.
        content_type = request.headers.get("content-type", "").lower()
        if (
            request.method in {"POST", "PUT", "PATCH", "DELETE"}
            and "application/json" in content_type
            and "multipart/form-data" not in content_type
        ):
            raw_body = await request.body()
            if raw_body and len(raw_body) <= MAX_JSON_INSPECT_BYTES:
                try:
                    parsed = json.loads(raw_body)
                except (ValueError, UnicodeDecodeError):
                    return None
                is_financial_body = bool(_FINANCIAL_BODY_EXEMPT_RE.match(request.url.path))
                body_rules = _COMMON_WAF_RULES if is_financial_body else strict_rules
                for value in _extract_json_strings(parsed):
                    hit = _match_rules(value, body_rules)
                    if hit:
                        return hit

        return None
