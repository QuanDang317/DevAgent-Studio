import os
from pathlib import Path
from typing import Any, Dict, List
from dotenv import dotenv_values, load_dotenv, set_key, unset_key

ROOT_DIR = Path(__file__).resolve().parent.parent
ENV_PATH = ROOT_DIR / ".env"
DATA_DIR = ROOT_DIR / "data"
DB_PATH = DATA_DIR / "team_agents.db"

SECRET_ENV_KEYS = {
    "GEMINI_API_KEY",
    "GROQ_API_KEY",
    "OPENROUTER_API_KEY",
    "DEEPSEEK_API_KEY",
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
}


def get_isolated_secret_env_path() -> Path:
    override = os.getenv("CREW_SECRET_ENV_PATH", "").strip()
    if override:
        return Path(override).expanduser()
    if os.name == "nt":
        base = Path(os.getenv("LOCALAPPDATA") or Path.home())
        return base / "CrewStudio" / "secrets.env"
    return Path.home() / ".config" / "crew-studio" / "secrets.env"


load_dotenv(ENV_PATH, override=True)
_env_mtime: float | None = ENV_PATH.stat().st_mtime if ENV_PATH.exists() else None

_initial_isolated_path = get_isolated_secret_env_path()
if _initial_isolated_path.exists():
    load_dotenv(_initial_isolated_path, override=True)
    _isolated_env_mtime: float | None = _initial_isolated_path.stat().st_mtime
else:
    _isolated_env_mtime = None
_isolated_env_path_cached: str = str(_initial_isolated_path)

DATA_DIR.mkdir(parents=True, exist_ok=True)


def get_default_workspace_dir() -> Path:
    p = (ROOT_DIR / "workspace").resolve()
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_workspace_dir() -> Path:
    # Lazy import to avoid circular import at module load time
    raw = ""
    try:
        from backend import database as db
        if db.DB_PATH.exists():
            raw = db.get_all_settings().get("workspace_dir", "") or ""
    except Exception:
        raw = ""
    if not raw:
        raw = os.getenv("WORKSPACE_DIR", "./workspace")
    p = Path(raw)
    if not p.is_absolute():
        p = (ROOT_DIR / p).resolve()
    else:
        p = p.resolve()
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_env_value(key: str, default: str = "") -> str:
    global _env_mtime, _isolated_env_mtime, _isolated_env_path_cached
    default_env_path = ROOT_DIR / ".env"

    if ENV_PATH != default_env_path:
        if ENV_PATH.exists():
            try:
                mtime = ENV_PATH.stat().st_mtime
                if _env_mtime != mtime:
                    load_dotenv(ENV_PATH, override=True)
                    _env_mtime = mtime
            except OSError:
                pass
        return os.getenv(key, default) or default

    env_reloaded = False
    if ENV_PATH.exists():
        try:
            mtime = ENV_PATH.stat().st_mtime
            if _env_mtime != mtime:
                load_dotenv(ENV_PATH, override=True)
                _env_mtime = mtime
                env_reloaded = True
        except OSError:
            pass

    isolated_path = get_isolated_secret_env_path()
    isolated_key = str(isolated_path)
    if isolated_path.exists():
        try:
            iso_mtime = isolated_path.stat().st_mtime
            if (
                env_reloaded
                or _isolated_env_path_cached != isolated_key
                or _isolated_env_mtime != iso_mtime
            ):
                load_dotenv(isolated_path, override=True)
                _isolated_env_mtime = iso_mtime
                _isolated_env_path_cached = isolated_key
        except OSError:
            pass
    else:
        _isolated_env_mtime = None
        _isolated_env_path_cached = isolated_key

    return os.getenv(key, default) or default


def set_env_values(updates: Dict[str, str]) -> None:
    global _env_mtime, _isolated_env_mtime, _isolated_env_path_cached
    default_env_path = ROOT_DIR / ".env"
    is_test_mode = ENV_PATH != default_env_path

    if is_test_mode:
        if not ENV_PATH.exists():
            ENV_PATH.write_text("", encoding="utf-8")
        for k, v in updates.items():
            set_key(str(ENV_PATH), k, v)
            os.environ[k] = v
        try:
            _env_mtime = ENV_PATH.stat().st_mtime
        except OSError:
            pass
        return

    isolated_path = get_isolated_secret_env_path()
    use_isolated = isolated_path.exists() or os.getenv("CREW_ISOLATED_SECRETS", "0") == "1"

    if not use_isolated:
        if not ENV_PATH.exists():
            ENV_PATH.write_text("", encoding="utf-8")
        for k, v in updates.items():
            set_key(str(ENV_PATH), k, v)
            os.environ[k] = v
        try:
            _env_mtime = ENV_PATH.stat().st_mtime
        except OSError:
            pass
        return

    for k, v in updates.items():
        if k in SECRET_ENV_KEYS:
            isolated_path.parent.mkdir(parents=True, exist_ok=True)
            if not isolated_path.exists():
                isolated_path.write_text("", encoding="utf-8")
            set_key(str(isolated_path), k, v)
            os.environ[k] = v
            try:
                _isolated_env_mtime = isolated_path.stat().st_mtime
                _isolated_env_path_cached = str(isolated_path)
            except OSError:
                pass
        else:
            if not ENV_PATH.exists():
                ENV_PATH.write_text("", encoding="utf-8")
            set_key(str(ENV_PATH), k, v)
            os.environ[k] = v
            try:
                _env_mtime = ENV_PATH.stat().st_mtime
            except OSError:
                pass


def get_secret_storage_info() -> Dict[str, Any]:
    isolated_path = get_isolated_secret_env_path()
    keys_in_isolated: List[str] = []
    if isolated_path.exists():
        try:
            vals = dotenv_values(isolated_path)
            keys_in_isolated = sorted(
                k for k, v in vals.items() if v is not None and str(v) != ""
            )
        except OSError:
            keys_in_isolated = []
    return {
        "isolated_path": str(isolated_path),
        "isolated_active": isolated_path.exists(),
        "legacy_env_exists": ENV_PATH.exists(),
        "keys_in_isolated": keys_in_isolated,
    }


def migrate_secrets_to_isolated_store() -> Dict[str, Any]:
    global _env_mtime, _isolated_env_mtime, _isolated_env_path_cached
    isolated_path = get_isolated_secret_env_path()
    migrated_keys: List[str] = []

    if ENV_PATH.exists():
        legacy_vals = dotenv_values(ENV_PATH)
        for k in sorted(SECRET_ENV_KEYS):
            val = legacy_vals.get(k)
            if val is not None and str(val) != "":
                isolated_path.parent.mkdir(parents=True, exist_ok=True)
                if not isolated_path.exists():
                    isolated_path.write_text("", encoding="utf-8")
                set_key(str(isolated_path), k, str(val))
                unset_key(str(ENV_PATH), k)
                os.environ[k] = str(val)
                migrated_keys.append(k)
        try:
            _env_mtime = ENV_PATH.stat().st_mtime
        except OSError:
            pass

    if isolated_path.exists():
        try:
            _isolated_env_mtime = isolated_path.stat().st_mtime
            _isolated_env_path_cached = str(isolated_path)
        except OSError:
            pass

    return {
        "ok": True,
        "migrated_keys": migrated_keys,
        "isolated_path": str(isolated_path),
    }


def mask_secret(val: str) -> str:
    if not val:
        return ""
    if len(val) <= 8:
        return "****"
    return f"{val[:4]}...{val[-4:]}"


def get_provider_status() -> Dict[str, Any]:
    gemini = get_env_value("GEMINI_API_KEY")
    groq = get_env_value("GROQ_API_KEY")
    openrouter = get_env_value("OPENROUTER_API_KEY")
    ollama_url = get_env_value("OLLAMA_BASE_URL", "http://localhost:11434/v1")
    return {
        "gemini": {"configured": bool(gemini), "preview": mask_secret(gemini)},
        "groq": {"configured": bool(groq), "preview": mask_secret(groq)},
        "openrouter": {"configured": bool(openrouter), "preview": mask_secret(openrouter)},
        "ollama": {"configured": bool(ollama_url), "base_url": ollama_url},
    }


MODEL_CATALOG: List[Dict[str, Any]] = [
    {
        "provider": "ollama",
        "model": "qwen2.5:3b",
        "label": "Ollama Local (qwen2.5:3b • Nhẹ cho CPU)",
        "tier": "local",
        "input_cost_per_1m": 0.0,
        "output_cost_per_1m": 0.0,
        "rpm_limit": 999,
        "rpd_limit": 99999,
    },
    {
        "provider": "gemini",
        "model": "gemini-3.8-flash",
        "label": "Gemini 3.8 Flash (Free Tier • Khuyên dùng)",
        "tier": "free",
        "input_cost_per_1m": 0.15,
        "output_cost_per_1m": 0.60,
        "rpm_limit": 15,
        "rpd_limit": 500,
    },
    {
        "provider": "gemini",
        "model": "gemini-3.5-flash-lite",
        "label": "Gemini 3.5 Flash-Lite (Free Tier • Nhanh & Nhẹ)",
        "tier": "free",
        "input_cost_per_1m": 0.075,
        "output_cost_per_1m": 0.30,
        "rpm_limit": 30,
        "rpd_limit": 1000,
    },
    {
        "provider": "gemini",
        "model": "gemini-3.1-flash-lite",
        "label": "Gemini 3.1 Flash-Lite (Free Tier • Siêu tiết kiệm)",
        "tier": "free",
        "input_cost_per_1m": 0.05,
        "output_cost_per_1m": 0.20,
        "rpm_limit": 30,
        "rpd_limit": 1000,
    },
    {
        "provider": "gemini",
        "model": "gemma-4-31b-it",
        "label": "Gemma 4 31B (Free Tier • Open Model)",
        "tier": "free",
        "input_cost_per_1m": 0.0,
        "output_cost_per_1m": 0.0,
        "rpm_limit": 30,
        "rpd_limit": 1000,
    },
    {
        "provider": "gemini",
        "model": "gemini-4-argon",
        "label": "Gemini 4 Argon (Paid Tier • Mạnh nhất)",
        "tier": "paid",
        "input_cost_per_1m": 1.25,
        "output_cost_per_1m": 5.00,
        "rpm_limit": 60,
        "rpd_limit": 2000,
    },
    {
        "provider": "groq",
        "model": "qwen/qwen3.8-27b",
        "label": "Groq Qwen 3.8 27B (Free Tier • Siêu nhanh ~0.7s)",
        "tier": "free",
        "input_cost_per_1m": 0.0,
        "output_cost_per_1m": 0.0,
        "rpm_limit": 30,
        "rpd_limit": 1000,
    },
    {
        "provider": "groq",
        "model": "openai/gpt-oss-120b",
        "label": "Groq GPT-OSS 120B (Free Tier • Mạnh & Nhanh ~1.5s)",
        "tier": "free",
        "input_cost_per_1m": 0.0,
        "output_cost_per_1m": 0.0,
        "rpm_limit": 30,
        "rpd_limit": 1000,
    },
    {
        "provider": "groq",
        "model": "openai/gpt-oss-20b",
        "label": "Groq GPT-OSS 20B (Free Tier • Nhẹ & Nhanh)",
        "tier": "free",
        "input_cost_per_1m": 0.0,
        "output_cost_per_1m": 0.0,
        "rpm_limit": 30,
        "rpd_limit": 14400,
    },
    {
        "provider": "groq",
        "model": "llama-3.3-70b-versatile",
        "label": "Groq Llama 3.3 70B Versatile (Free Tier • Dự phòng ổn định)",
        "tier": "free",
        "input_cost_per_1m": 0.0,
        "output_cost_per_1m": 0.0,
        "rpm_limit": 30,
        "rpd_limit": 1000,
    },
    {
        "provider": "groq",
        "model": "llama-3.1-8b-instant",
        "label": "Groq Llama 3.1 8B Instant (Free Tier • Siêu nhẹ & Nhanh)",
        "tier": "free",
        "input_cost_per_1m": 0.0,
        "output_cost_per_1m": 0.0,
        "rpm_limit": 30,
        "rpd_limit": 14400,
    },
    {
        "provider": "openrouter",
        "model": "meta-llama/llama-3.3-70b-instruct:free",
        "label": "OpenRouter Llama 3.3 70B (:free)",
        "tier": "free",
        "input_cost_per_1m": 0.0,
        "output_cost_per_1m": 0.0,
        "rpm_limit": 20,
        "rpd_limit": 50,
    },
    {
        "provider": "openrouter",
        "model": "google/gemma-3-27b-it:free",
        "label": "OpenRouter Gemma 3 27B (:free)",
        "tier": "free",
        "input_cost_per_1m": 0.0,
        "output_cost_per_1m": 0.0,
        "rpm_limit": 20,
        "rpd_limit": 50,
    },
    {
        "provider": "ollama",
        "model": "llama3.2",
        "label": "Ollama Local (llama3.2 • Không giới hạn)",
        "tier": "local",
        "input_cost_per_1m": 0.0,
        "output_cost_per_1m": 0.0,
        "rpm_limit": 999,
        "rpd_limit": 99999,
    },
    {
        "provider": "ollama",
        "model": "qwen2.5-coder:7b",
        "label": "Ollama Local (qwen2.5-coder:7b • Code)",
        "tier": "local",
        "input_cost_per_1m": 0.0,
        "output_cost_per_1m": 0.0,
        "rpm_limit": 999,
        "rpd_limit": 99999,
    },
]


def estimate_cost_usd(provider: str, model: str, tokens_in: int, tokens_out: int) -> float:
    for item in MODEL_CATALOG:
        if item["provider"] == provider and item["model"] == model:
            return round(
                (tokens_in / 1_000_000) * item["input_cost_per_1m"]
                + (tokens_out / 1_000_000) * item["output_cost_per_1m"],
                6,
            )
    return 0.0
