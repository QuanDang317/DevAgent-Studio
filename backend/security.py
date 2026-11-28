import os
import secrets
from typing import Dict, Set
from urllib.parse import urlparse, urlsplit

from fastapi import HTTPException, Request, WebSocket, status

from backend.config import get_env_value

SESSION_COOKIE_NAME = "crew_session"
SESSION_TOKEN = secrets.token_urlsafe(32)

SECRET_ENV_KEYS = {
    "GEMINI_API_KEY",
    "GROQ_API_KEY",
    "OPENROUTER_API_KEY",
    "DEEPSEEK_API_KEY",
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
}

_CORE_SAFE_SUBPROCESS_ENV_KEYS = frozenset(
    {
        "PATH",
        "HOME",
        "USER",
        "LOGNAME",
        "SHELL",
        "TERM",
        "COLORTERM",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "TZ",
        "TMPDIR",
        "TEMP",
        "TMP",
        "PWD",
        "VIRTUAL_ENV",
        "PYTHONIOENCODING",
        "PYTHONUTF8",
        "PYTHONDONTWRITEBYTECODE",
        "NO_COLOR",
        "FORCE_COLOR",
        "CI",
    }
)

_WINDOWS_SAFE_SUBPROCESS_ENV_KEYS = frozenset(
    {
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "PATHEXT",
        "SYSTEMDRIVE",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "PROGRAMW6432",
        "PROGRAMDATA",
        "COMMONPROGRAMFILES",
        "COMMONPROGRAMFILES(X86)",
        "LOCALAPPDATA",
        "APPDATA",
        "USERPROFILE",
        "HOMEDRIVE",
        "HOMEPATH",
        "OS",
        "NUMBER_OF_PROCESSORS",
        "PROCESSOR_ARCHITECTURE",
        "PSMODULEPATH",
        "USERNAME",
        "COMPUTERNAME",
    }
)

_TOOLCHAIN_SAFE_SUBPROCESS_ENV_KEYS = frozenset(
    {
        "NODE_ENV",
        "NODE_OPTIONS",
        "NPM_CONFIG_CACHE",
        "PIP_DISABLE_PIP_VERSION_CHECK",
        "GIT_TERMINAL_PROMPT",
    }
)

SAFE_SUBPROCESS_ENV_KEYS = (
    _CORE_SAFE_SUBPROCESS_ENV_KEYS
    | _TOOLCHAIN_SAFE_SUBPROCESS_ENV_KEYS
    | (_WINDOWS_SAFE_SUBPROCESS_ENV_KEYS if os.name == "nt" else frozenset())
)

ALLOWED_HOSTNAMES = {"localhost", "127.0.0.1", "::1", "[::1]", "testserver"}


def get_allowed_hostnames() -> Set[str]:
    """Return allowed HTTP Host names (localhost defaults + explicit opt-in ALLOWED_HOSTS for LAN proxy)."""
    allowed = set(ALLOWED_HOSTNAMES)
    raw_extra = get_env_value("ALLOWED_HOSTS", "")
    for item in raw_extra.split(","):
        candidate = item.strip().lower()
        if not candidate or candidate == "*":
            continue
        if any(ch in candidate for ch in ("*", "@", "/", "\\", " ", "\t", "\r", "\n")):
            continue
        if candidate == "::1":
            allowed.add("::1")
            continue
        try:
            parsed = urlsplit(f"//{candidate}")
            _ = parsed.port
        except ValueError:
            continue
        host = (parsed.hostname or "").lower()
        if host and host != "*":
            allowed.add(host)
    return allowed


def is_allowed_host(host: str | None) -> bool:
    """Validate HTTP Host header against localhost defaults + explicit ALLOWED_HOSTS (anti-DNS-rebinding)."""
    if not host:
        return False
    raw = host.strip().lower()
    if not raw or any(ch in raw for ch in ("@", "/", "\\", "?", "#", " ", "\t", "\r", "\n")):
        return False
    if raw == "::1":
        return True
    try:
        parsed = urlsplit(f"//{raw}")
        _ = parsed.port
    except ValueError:
        return False
    if parsed.path or parsed.query or parsed.fragment:
        return False
    hostname = (parsed.hostname or "").lower()
    return hostname in get_allowed_hostnames()


def _normalize_origin(raw_origin: str) -> str:
    """Normalize an HTTP(S) origin and strip default ports (:80 for http, :443 for https)."""
    parsed = urlparse((raw_origin or "").strip())
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https") or not parsed.hostname:
        return ""
    if parsed.username is not None or parsed.password is not None:
        return ""
    try:
        port = parsed.port
    except ValueError:
        return ""
    host = parsed.hostname.lower()
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    if port is None or (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        return f"{scheme}://{host}"
    return f"{scheme}://{host}:{port}"


def get_allowed_origins() -> Set[str]:
    origins = {
        "http://localhost:8899",
        "http://127.0.0.1:8899",
    }
    for env_key, default_val in (("APP_PORT", "8899"), ("PUBLIC_APP_PORT", "")):
        raw_port = get_env_value(env_key, default_val).strip()
        if raw_port.isascii() and raw_port.isdigit():
            port_num = int(raw_port)
            if 1 <= port_num <= 65535:
                origins.add(_normalize_origin(f"http://localhost:{port_num}"))
                origins.add(_normalize_origin(f"http://127.0.0.1:{port_num}"))

    raw_extra = get_env_value("ALLOWED_ORIGINS", "")
    for item in raw_extra.split(","):
        norm = _normalize_origin(item)
        if norm:
            origins.add(norm)

    if get_env_value("ALLOW_DEV_ORIGINS", "0") == "1":
        origins.update(
            {
                "http://localhost:8000",
                "http://127.0.0.1:8000",
                "http://localhost:5173",
                "http://127.0.0.1:5173",
            }
        )
    origins.discard("")
    return origins


def is_allowed_origin(origin: str | None) -> bool:
    if not origin:
        return True
    normalized = _normalize_origin(origin)
    return bool(normalized) and normalized in get_allowed_origins()


def _check_sec_fetch_site(sec_fetch_site: str | None, origin: str | None) -> str | None:
    if not sec_fetch_site:
        return None
    if sec_fetch_site not in ("same-origin", "same-site", "none"):
        return "Chặn yêu cầu cross-site."
    if sec_fetch_site == "same-site":
        if not origin or not is_allowed_origin(origin):
            return "Chặn yêu cầu same-site không có Origin hợp lệ."
    return None


def verify_http_request(request: Request) -> None:
    """Enforce localhost Host + Origin/Sec-Fetch-Site + unconditional session token for HTTP requests."""
    if not is_allowed_host(request.headers.get("host")):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Host không được phép truy cập.",
        )

    origin = request.headers.get("origin")
    if origin and not is_allowed_origin(origin):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Origin không được phép truy cập.",
        )

    sec_err = _check_sec_fetch_site(request.headers.get("sec-fetch-site"), origin)
    if sec_err:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=sec_err,
        )

    header_token = request.headers.get("x-session-token")
    cookie_token = request.cookies.get(SESSION_COOKIE_NAME)
    token = header_token or cookie_token or ""
    if not secrets.compare_digest(token, SESSION_TOKEN):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Thiếu hoặc sai session token. Hãy tải lại trang.",
        )


async def verify_websocket_auth(websocket: WebSocket, require_token: bool = True) -> bool:
    """Reject DNS-rebinding Host, cross-origin WS (CSWSH) and invalid session tokens before accept()."""
    if not is_allowed_host(websocket.headers.get("host")):
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason="Host not allowed")
        return False

    origin = websocket.headers.get("origin")
    if origin and not is_allowed_origin(origin):
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason="Origin not allowed")
        return False

    sec_err = _check_sec_fetch_site(websocket.headers.get("sec-fetch-site"), origin)
    if sec_err:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason="Cross-site blocked")
        return False

    if require_token:
        q_token = websocket.query_params.get("token")
        c_token = websocket.cookies.get(SESSION_COOKIE_NAME)
        token = q_token or c_token or ""
        if not secrets.compare_digest(token, SESSION_TOKEN):
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason="Invalid session token")
            return False

    return True


def build_sanitized_subprocess_env() -> Dict[str, str]:
    """Return a strictly allowlisted copy of os.environ so child processes cannot read secrets."""
    secret_keys = {k.upper() for k in SECRET_ENV_KEYS}
    if os.name == "nt":
        allowed = {k.upper() for k in SAFE_SUBPROCESS_ENV_KEYS}
        return {
            k: v
            for k, v in os.environ.items()
            if k.upper() in allowed and k.upper() not in secret_keys
        }
    return {
        k: v
        for k, v in os.environ.items()
        if k in SAFE_SUBPROCESS_ENV_KEYS and k.upper() not in secret_keys
    }
