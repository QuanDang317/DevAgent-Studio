import asyncio
import base64
import json
import weakref
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

import httpx
from google import genai

from backend import database as db
from backend.config import estimate_cost_usd, get_env_value
from backend.permission_engine import DEFAULT_ROLE_TOOLS, get_effective_allowed_tools
from backend.tools import (
    ToolExecutionContext,
    _effective_workspace,
    _resolve_safe_path,
    get_gemini_tools,
    get_openai_tools,
)


@dataclass
class LLMResult:
    text: str
    provider: str
    model: str
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    artifacts: List[Dict[str, Any]] = field(default_factory=list)
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)
    used_fallback: bool = False
    error: Optional[str] = None


class QuotaExceededError(Exception):
    pass


class RateLimitError(Exception):
    """Retryable transient error: 429, timeout, network hiccup, or HTTP 5xx."""
    pass


class ContextLengthError(Exception):
    """Input/payload too large (HTTP 413 or context length exceeded), eligible for fallback."""
    pass


class MissingKeyError(Exception):
    pass


# ---------------- Shared HTTP Client Pool ----------------

_http_clients: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, httpx.AsyncClient]" = (
    weakref.WeakKeyDictionary()
)


def _get_http_client() -> httpx.AsyncClient:
    loop = asyncio.get_running_loop()
    client = _http_clients.get(loop)
    if client is None or client.is_closed:
        client = httpx.AsyncClient(timeout=httpx.Timeout(180.0, connect=10.0))
        _http_clients[loop] = client
    return client


# ---------------- Atomic In-Flight Quota Reservation ----------------

_quota_lock = asyncio.Lock()
_inflight_global = {"requests": 0, "tokens": 0, "cost": 0.0}
_inflight_by_agent: Dict[str, Dict[str, Any]] = {}


def _estimate_call_budget(provider: str, model: str, transcript_chars: int) -> tuple[int, float]:
    est_in = max(200, transcript_chars // 3 + 300)
    est_out = 1000
    est_cost = estimate_cost_usd(provider, model, est_in, est_out)
    return est_in + est_out, est_cost


def _read_quota_snapshot(agent_id: str) -> tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
    return (
        db.get_all_settings(),
        db.get_usage_summary(),
        db.get_agent_today_usage(agent_id),
    )


@asynccontextmanager
async def reserve_quota(agent: Dict[str, Any], provider: str, model: str, transcript_chars: int = 2000):
    """Atomically verify and reserve budget before dispatching any provider call."""
    est_tokens, est_cost = _estimate_call_budget(provider, model, transcript_chars)
    agent_id = agent["id"]

    async with _quota_lock:
        settings, summary, ag_usage = await asyncio.to_thread(_read_quota_snapshot, agent_id)
        if settings["paused"]:
            raise QuotaExceededError(
                "Hệ thống đang ở chế độ Tạm dừng (Paused). Hãy bấm Tiếp tục ở tab Quota."
            )

        today = summary["today"]

        proj_req = today["requests"] + _inflight_global["requests"] + 1
        proj_tok = today["total_tokens"] + _inflight_global["tokens"] + est_tokens
        proj_cost = today["cost_usd"] + _inflight_global["cost"] + est_cost

        if proj_req > settings["daily_request_limit"]:
            raise QuotaExceededError(
                f"Đã đạt giới hạn {settings['daily_request_limit']} request/ngày của toàn hệ thống."
            )
        if proj_tok > settings["daily_token_limit"]:
            raise QuotaExceededError(
                f"Ngân sách token dự kiến vượt giới hạn {settings['daily_token_limit']:,} token/ngày."
            )
        if proj_cost > settings["daily_cost_limit"]:
            raise QuotaExceededError(
                f"Chi phí ước tính vượt ngưỡng ${settings['daily_cost_limit']:.2f}/ngày."
            )

        ag_inf = _inflight_by_agent.get(agent_id, {"requests": 0, "tokens": 0})
        if ag_usage["requests"] + ag_inf["requests"] + 1 > agent["daily_request_limit"]:
            raise QuotaExceededError(
                f"{agent['name']} đã dùng hết {agent['daily_request_limit']} lượt/ngày."
            )
        if ag_usage["total_tokens"] + ag_inf["tokens"] + est_tokens > agent["daily_token_limit"]:
            raise QuotaExceededError(
                f"{agent['name']} đã chạm giới hạn {agent['daily_token_limit']:,} token/ngày."
            )

        # Reserve atomically
        _inflight_global["requests"] += 1
        _inflight_global["tokens"] += est_tokens
        _inflight_global["cost"] += est_cost
        if agent_id not in _inflight_by_agent:
            _inflight_by_agent[agent_id] = {"requests": 0, "tokens": 0}
        _inflight_by_agent[agent_id]["requests"] += 1
        _inflight_by_agent[agent_id]["tokens"] += est_tokens

    try:
        yield
    finally:
        async with _quota_lock:
            _inflight_global["requests"] = max(0, _inflight_global["requests"] - 1)
            _inflight_global["tokens"] = max(0, _inflight_global["tokens"] - est_tokens)
            _inflight_global["cost"] = max(0.0, _inflight_global["cost"] - est_cost)
            if agent_id in _inflight_by_agent:
                _inflight_by_agent[agent_id]["requests"] = max(0, _inflight_by_agent[agent_id]["requests"] - 1)
                _inflight_by_agent[agent_id]["tokens"] = max(0, _inflight_by_agent[agent_id]["tokens"] - est_tokens)


def _ensure_not_paused_or_cancelled(tool_ctx: Optional[ToolExecutionContext]) -> None:
    if tool_ctx and tool_ctx.is_cancelled_cb and tool_ctx.is_cancelled_cb():
        raise asyncio.CancelledError("Tác vụ đã bị dừng.")
    if db.get_all_settings().get("paused"):
        raise QuotaExceededError("Hệ thống vừa được chuyển sang Tạm dừng (Paused).")


def _resolve_allowed_tools(
    agent: Dict[str, Any],
    tool_ctx: Optional[ToolExecutionContext],
) -> Optional[Set[str]]:
    if not tool_ctx:
        return None
    eff_agent = agent
    if not agent.get("role") and not agent.get("allowed_tools"):
        ag_id = str(agent.get("id", "")).lower()
        if ag_id in DEFAULT_ROLE_TOOLS:
            eff_agent = {**agent, "role": ag_id}
    return get_effective_allowed_tools(eff_agent, tool_ctx.task_contract)


def _task_token_budget_exceeded(tool_ctx: Optional[ToolExecutionContext], total_tokens: int) -> bool:
    if not tool_ctx or not tool_ctx.task_contract:
        return False
    max_toks = tool_ctx.task_contract.get("max_tokens")
    return isinstance(max_toks, int) and max_toks > 0 and total_tokens >= max_toks


def _format_history_as_transcript(history: List[Dict[str, Any]], current_agent_name: str) -> str:
    lines = ["<conversation_history>"]
    for m in history[-20:]:
        who = m.get("sender_name", "User")
        role_tag = "Sếp (Người dùng)" if m.get("sender_type") == "user" else str(who)
        safe_sender = role_tag.replace('"', "'").replace("<", "").replace(">", "")
        content = m.get("content", "")
        if len(content) > 2500:
            content = content[:2500] + "..."
        arts = m.get("artifacts") or []
        art_note = ""
        if arts:
            art_names = ", ".join(a.get("path", a.get("filename", "")) for a in arts)
            art_note = f" [File đính kèm: {art_names}]"
        lines.append(f'<turn sender="{safe_sender}">\n{content}{art_note}\n</turn>')
    lines.append("</conversation_history>")
    lines.append(
        f"Bây giờ đến lượt bạn ({current_agent_name}): nếu nhiệm vụ cần thao tác file, dữ liệu, code, test hoặc RAG, hãy gọi thẳng function tool ngay lập tức thay vì chỉ hứa hẹn bằng chữ; sau đó tổng hợp kết quả ngắn gọn bằng tiếng Việt."
    )
    return "\n".join(lines)


_IMAGE_MIME_BY_EXT = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}


def _collect_vision_images(
    history: List[Dict[str, Any]],
    workspace_override: Optional[Path] = None,
    max_images: int = 4,
    max_bytes_each: int = 6 * 1024 * 1024,
) -> List[Dict[str, str]]:
    """Collect up to `max_images` safe workspace images from the last 5 turns (prioritizing user turns)."""
    if not history or max_images <= 0:
        return []

    ws = _effective_workspace(workspace_override)
    recent = history[-5:]
    ordered_msgs = [m for m in reversed(recent) if m.get("sender_type") == "user"] + [
        m for m in reversed(recent) if m.get("sender_type") != "user"
    ]

    collected: List[Dict[str, str]] = []
    seen_paths: Set[str] = set()

    for msg in ordered_msgs:
        arts = msg.get("artifacts") or []
        if not isinstance(arts, list):
            continue
        for art in arts:
            if not isinstance(art, dict):
                continue
            raw_path = str(art.get("path", "")).strip()
            if not raw_path:
                continue
            ext = Path(raw_path).suffix.lower()
            mime = _IMAGE_MIME_BY_EXT.get(ext)
            if not mime:
                continue
            try:
                target = _resolve_safe_path(raw_path, workspace_override=ws)
            except ValueError:
                continue
            if not target.exists() or not target.is_file():
                continue
            try:
                size = target.stat().st_size
                if size <= 0 or size > max_bytes_each:
                    continue
                rel = target.relative_to(ws).as_posix()
                if rel in seen_paths:
                    continue
                b64_str = base64.b64encode(target.read_bytes()).decode("ascii")
            except OSError:
                continue
            seen_paths.add(rel)
            collected.append({"path": rel, "mime_type": mime, "data": b64_str})
            if len(collected) >= max_images:
                return collected
    return collected


def _classify_gemini_error(exc: Exception, prefix: str) -> Exception:
    err_msg = str(exc)
    lower = err_msg.lower()
    if isinstance(exc, (asyncio.TimeoutError, httpx.TimeoutException)):
        return RateLimitError(f"{prefix}: timeout ({err_msg[:180]})")
    if any(k in lower for k in ("413", "context_length", "context length", "too large", "exceeds the maximum")):
        return ContextLengthError(f"{prefix}: vượt giới hạn ngữ cảnh ({err_msg[:180]})")
    if any(k in lower for k in ("429", "resource_exhausted", "quota", "timeout", "timed out", "500", "502", "503", "504", "unavailable")):
        return RateLimitError(f"{prefix}: {err_msg[:220]}")
    return exc


async def _call_gemini(
    agent: Dict[str, Any],
    model: str,
    system_instruction: str,
    history: List[Dict[str, Any]],
    tool_ctx: Optional[ToolExecutionContext],
    max_tool_rounds: int = 8,
) -> LLMResult:
    api_key = get_env_value("GEMINI_API_KEY")
    if not api_key:
        raise MissingKeyError("Chưa cấu hình GEMINI_API_KEY.")

    client = genai.Client(api_key=api_key)
    prompt_text = _format_history_as_transcript(history, agent["name"])
    vision_images = _collect_vision_images(
        history,
        workspace_override=tool_ctx.workspace_override if tool_ctx else None,
    )
    allowed_tools = _resolve_allowed_tools(agent, tool_ctx)
    tools = get_gemini_tools(allowed_tools) if tool_ctx else None

    total_in = 0
    total_out = 0

    def _create_interaction(kwargs: Dict[str, Any]):
        return client.interactions.create(**kwargs)

    if vision_images:
        gemini_input: Any = [
            {"type": "text", "text": prompt_text},
            *[
                {"type": "image", "data": img["data"], "mime_type": img["mime_type"]}
                for img in vision_images
            ],
        ]
    else:
        gemini_input = prompt_text

    req_kwargs: Dict[str, Any] = {
        "model": model,
        "input": gemini_input,
        "system_instruction": system_instruction,
        "timeout": 45.0,
    }
    if model in ("gemini-3.8-flash", "gemini-4-argon"):
        req_kwargs["generation_config"] = {"thinking_level": "low"}
    if tools and max_tool_rounds > 0:
        req_kwargs["tools"] = tools

    _ensure_not_paused_or_cancelled(tool_ctx)
    async with reserve_quota(agent, "gemini", model, len(prompt_text)):
        try:
            interaction = await asyncio.to_thread(_create_interaction, req_kwargs)
        except Exception as exc:
            classified = _classify_gemini_error(exc, "Gemini lỗi tạm thời/quota")
            if classified is not exc:
                raise classified from exc
            raise

    def _accumulate_usage(inter: Any) -> None:
        nonlocal total_in, total_out
        usage = getattr(inter, "usage", None)
        if usage:
            total_in += int(getattr(usage, "total_input_tokens", 0) or 0)
            out_tok = int(getattr(usage, "total_output_tokens", 0) or 0)
            thought_tok = int(getattr(usage, "total_thought_tokens", 0) or 0)
            tool_tok = int(getattr(usage, "total_tool_use_tokens", 0) or 0)
            total_out += out_tok + thought_tok + tool_tok

    _accumulate_usage(interaction)

    def _extract_step_text(inter: Any) -> str:
        t = getattr(inter, "output_text", None) or ""
        if t:
            return t
        parts: List[str] = []
        for s in getattr(inter, "steps", None) or []:
            if getattr(s, "type", None) == "model_output":
                for c in getattr(s, "content", None) or []:
                    ct = getattr(c, "text", None)
                    if ct:
                        parts.append(ct)
        return "\n".join(parts).strip()

    rounds = 0
    nudged_action = False
    while tool_ctx and rounds < max_tool_rounds:
        _ensure_not_paused_or_cancelled(tool_ctx)
        steps = getattr(interaction, "steps", None) or []
        fn_calls = [s for s in steps if getattr(s, "type", None) == "function_call"]
        if not fn_calls:
            # Guard against lightweight models (e.g. flash-lite) replying with "I'll start now!" without emitting any tool call
            if (
                not nudged_action
                and rounds == 0
                and tools
                and getattr(interaction, "id", None)
                and not tool_ctx.tool_call_logs
            ):
                prelim_text = _extract_step_text(interaction).lower()
                promise_markers = (
                    "nhận lệnh",
                    "bắt tay vào",
                    "tiến hành",
                    "ngay đây",
                    "để mình xử lý",
                    "sẽ tạo",
                    "write_file",
                    "profile_dataset",
                    "query_dataset_sql",
                    "edit_file",
                )
                if len(prelim_text) < 900 and any(m in prelim_text for m in promise_markers):
                    nudged_action = True
                    nudge_kwargs: Dict[str, Any] = {
                        "model": model,
                        "previous_interaction_id": interaction.id,
                        "input": (
                            "Đừng chỉ nói 'nhận lệnh' hay liệt kê kế hoạch bằng chữ. "
                            "Hãy GỌI NGAY function tool tương ứng (ví dụ `write_file`, `edit_file`, `profile_dataset`, `query_dataset_sql`, `run_data_script`) để thực thi bước đầu tiên ngay bây giờ."
                        ),
                        "system_instruction": system_instruction,
                        "tools": tools,
                        "timeout": 45.0,
                    }
                    if model in ("gemini-3.8-flash", "gemini-4-argon"):
                        nudge_kwargs["generation_config"] = {"thinking_level": "low"}
                    async with reserve_quota(agent, "gemini", model, 400):
                        try:
                            interaction = await asyncio.to_thread(_create_interaction, nudge_kwargs)
                            _accumulate_usage(interaction)
                            continue
                        except Exception:
                            break
            break
        rounds += 1
        result_inputs: List[Dict[str, Any]] = []
        for fc in fn_calls:
            _ensure_not_paused_or_cancelled(tool_ctx)
            fn_name = getattr(fc, "name", "")
            fn_id = getattr(fc, "id", "")
            fn_args = getattr(fc, "arguments", None) or {}
            if isinstance(fn_args, str):
                try:
                    fn_args = json.loads(fn_args)
                except Exception:
                    fn_args = {}
            out = await tool_ctx.execute(fn_name, fn_args)
            result_inputs.append(
                {
                    "type": "function_result",
                    "call_id": fn_id,
                    "name": fn_name,
                    "result": json.dumps(out, ensure_ascii=False),
                }
            )

        budget_hit = _task_token_budget_exceeded(tool_ctx, total_in + total_out)
        follow_kwargs: Dict[str, Any] = {
            "model": model,
            "previous_interaction_id": interaction.id,
            "input": result_inputs,
            "system_instruction": system_instruction,
            "timeout": 45.0,
        }
        # On the final allowed round or when task token budget is reached, omit tools for final synthesis
        if tools and rounds < max_tool_rounds and not budget_hit:
            follow_kwargs["tools"] = tools
        if model in ("gemini-3.8-flash", "gemini-4-argon"):
            follow_kwargs["generation_config"] = {"thinking_level": "low"}

        _ensure_not_paused_or_cancelled(tool_ctx)
        async with reserve_quota(agent, "gemini", model, len(json.dumps(result_inputs))):
            try:
                interaction = await asyncio.to_thread(_create_interaction, follow_kwargs)
            except Exception as exc:
                classified = _classify_gemini_error(exc, "Gemini lỗi tạm thời khi gọi tool")
                if classified is not exc:
                    raise classified from exc
                raise
        _accumulate_usage(interaction)
        if tool_ctx.waiting_human_question or budget_hit:
            break

    output_text = getattr(interaction, "output_text", None) or ""
    if not output_text:
        parts: List[str] = []
        for s in getattr(interaction, "steps", None) or []:
            if getattr(s, "type", None) == "model_output":
                for c in getattr(s, "content", None) or []:
                    t = getattr(c, "text", None)
                    if t:
                        parts.append(t)
        output_text = "\n".join(parts).strip()

    if not output_text and tool_ctx and tool_ctx.created_artifacts:
        names = ", ".join(a["filename"] for a in tool_ctx.created_artifacts)
        output_text = f"Mình đã hoàn thành và tạo xong file: {names}."
    if not output_text and tool_ctx and tool_ctx.waiting_human_question:
        output_text = f"**Cần xác nhận từ bạn:** {tool_ctx.waiting_human_question}"

    cost = estimate_cost_usd("gemini", model, total_in, total_out)
    return LLMResult(
        text=output_text or "(Không có nội dung phản hồi)",
        provider="gemini",
        model=model,
        tokens_in=total_in,
        tokens_out=total_out,
        cost_usd=cost,
        artifacts=tool_ctx.created_artifacts if tool_ctx else [],
        tool_calls=tool_ctx.tool_call_logs if tool_ctx else [],
    )


async def _call_openai_compat(
    agent: Dict[str, Any],
    provider: str,
    model: str,
    system_instruction: str,
    history: List[Dict[str, Any]],
    tool_ctx: Optional[ToolExecutionContext],
    max_tool_rounds: int = 5,
) -> LLMResult:
    if provider == "groq":
        api_key = get_env_value("GROQ_API_KEY")
        if not api_key:
            raise MissingKeyError("Chưa cấu hình GROQ_API_KEY.")
        base_url = "https://api.groq.com/openai/v1/chat/completions"
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    elif provider == "openrouter":
        api_key = get_env_value("OPENROUTER_API_KEY")
        if not api_key:
            raise MissingKeyError("Chưa cấu hình OPENROUTER_API_KEY.")
        base_url = "https://openrouter.ai/api/v1/chat/completions"
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": f"http://localhost:{get_env_value('APP_PORT', '8899')}",
            "X-Title": "Crew Studio",
        }
    elif provider == "ollama":
        ollama_base = get_env_value("OLLAMA_BASE_URL", "http://localhost:11434/v1").rstrip("/")
        base_url = f"{ollama_base}/chat/completions"
        headers = {"Content-Type": "application/json"}
    else:
        raise ValueError(f"Provider không được hỗ trợ: {provider}")

    transcript = _format_history_as_transcript(history, agent["name"])
    vision_images = _collect_vision_images(
        history,
        workspace_override=tool_ctx.workspace_override if tool_ctx else None,
    )
    has_multimodal_user = bool(vision_images)
    if vision_images:
        user_msg: Dict[str, Any] = {
            "role": "user",
            "content": [
                {"type": "text", "text": transcript},
                *[
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{img['mime_type']};base64,{img['data']}"},
                    }
                    for img in vision_images
                ],
            ],
        }
    else:
        user_msg = {"role": "user", "content": transcript}

    messages: List[Dict[str, Any]] = [
        {"role": "system", "content": system_instruction},
        user_msg,
    ]

    allowed_tools = _resolve_allowed_tools(agent, tool_ctx)
    tools = get_openai_tools(allowed_tools) if tool_ctx else None
    total_in = 0
    total_out = 0

    def _estimate_messages_chars() -> int:
        if not has_multimodal_user:
            return len(json.dumps(messages, ensure_ascii=False))
        text_chars = len(system_instruction) + len(transcript) + 1000 * len(vision_images)
        for m in messages[2:]:
            text_chars += len(json.dumps(m, ensure_ascii=False))
        return text_chars

    client = _get_http_client()
    final_text = ""
    for round_idx in range(max_tool_rounds + 1):
        _ensure_not_paused_or_cancelled(tool_ctx)
        budget_hit = _task_token_budget_exceeded(tool_ctx, total_in + total_out)
        payload: Dict[str, Any] = {"model": model, "messages": messages}
        # Only pass tools before the final synthesis round and within task token budget
        if tools and round_idx < max_tool_rounds and not budget_hit:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        async with reserve_quota(agent, provider, model, _estimate_messages_chars()):
            try:
                resp = await client.post(base_url, headers=headers, json=payload)
            except (httpx.TimeoutException, asyncio.TimeoutError, httpx.ConnectError, httpx.NetworkError) as net_err:
                raise RateLimitError(f"{provider} lỗi mạng/timeout: {str(net_err)[:200]}")

        if has_multimodal_user and resp.status_code in (400, 422):
            img_names = ", ".join(img["path"] for img in vision_images)
            fallback_note = (
                f"\n\n[Lưu ý: model dự phòng `{provider}/{model}` không hỗ trợ đọc ảnh trực tiếp ({img_names}); "
                "hãy trả lời dựa trên ngữ cảnh văn bản hiện có.]"
            )
            messages = [
                messages[0],
                {"role": "user", "content": transcript + fallback_note},
                *messages[2:],
            ]
            payload = {**payload, "messages": messages}
            has_multimodal_user = False
            async with reserve_quota(agent, provider, model, _estimate_messages_chars()):
                try:
                    resp = await client.post(base_url, headers=headers, json=payload)
                except (httpx.TimeoutException, asyncio.TimeoutError, httpx.ConnectError, httpx.NetworkError) as net_err:
                    raise RateLimitError(f"{provider} lỗi mạng/timeout: {str(net_err)[:200]}")

        if resp.status_code == 413 or (
            resp.status_code == 400
            and any(k in resp.text.lower() for k in ("context_length", "context length", "maximum context", "too large", "too long"))
        ):
            raise ContextLengthError(f"{provider} vượt giới hạn ngữ cảnh HTTP {resp.status_code}: {resp.text[:200]}")
        if resp.status_code == 429 or resp.status_code >= 500:
            raise RateLimitError(f"{provider} HTTP {resp.status_code}: {resp.text[:200]}")
        if resp.status_code >= 400:
            raise RuntimeError(f"{provider} lỗi HTTP {resp.status_code}: {resp.text[:260]}")

        data = resp.json()
        usage = data.get("usage") or {}
        total_in += int(usage.get("prompt_tokens", 0) or 0)
        total_out += int(usage.get("completion_tokens", 0) or 0)

        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        tcalls = msg.get("tool_calls") or []
        final_text = (msg.get("content") or "").strip()

        if not tcalls or not tool_ctx or round_idx >= max_tool_rounds:
            break

        messages.append(msg)
        for tc in tcalls:
            _ensure_not_paused_or_cancelled(tool_ctx)
            fn = tc.get("function") or {}
            fn_name = fn.get("name", "")
            raw_args = fn.get("arguments", "{}")
            try:
                parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
            except Exception:
                parsed_args = {}
            out = await tool_ctx.execute(fn_name, parsed_args)
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc.get("id", "call_1"),
                    "name": fn_name,
                    "content": json.dumps(out, ensure_ascii=False),
                }
            )
        if tool_ctx.waiting_human_question:
            break

    if not final_text and tool_ctx and tool_ctx.created_artifacts:
        names = ", ".join(a["filename"] for a in tool_ctx.created_artifacts)
        final_text = f"Mình đã hoàn thành và lưu file: {names}."
    if not final_text and tool_ctx and tool_ctx.waiting_human_question:
        final_text = f"**Cần xác nhận từ bạn:** {tool_ctx.waiting_human_question}"

    cost = estimate_cost_usd(provider, model, total_in, total_out)
    return LLMResult(
        text=final_text or "(Không có phản hồi)",
        provider=provider,
        model=model,
        tokens_in=total_in,
        tokens_out=total_out,
        cost_usd=cost,
        artifacts=tool_ctx.created_artifacts if tool_ctx else [],
        tool_calls=tool_ctx.tool_call_logs if tool_ctx else [],
    )


async def _run_demo_mode(
    agent: Dict[str, Any],
    history: List[Dict[str, Any]],
    is_group: bool,
) -> LLMResult:
    """Lightweight read-only Demo simulation (never mutates user workspace files or real tasks)."""
    await asyncio.sleep(0.6)
    last_user_msg = ""
    for m in reversed(history):
        if m.get("sender_type") == "user":
            last_user_msg = m.get("content", "")
            break

    role = agent["role"]
    all_agents = {a["role"]: a["name"] for a in db.list_agents()}
    n_content = all_agents.get("content", "Linh")
    n_reviewer = all_agents.get("reviewer", "Bình")

    if role == "leader":
        text = (
            f"**[Mô phỏng Demo — không ghi file thật]**\n\n"
            f"Đã nhận mục tiêu: *\"{last_user_msg[:90]}\"*. "
            f"{f'Đang phối hợp @{n_content} chuẩn bị dàn ý mẫu.' if is_group else 'Hãy tắt Demo Mode và thêm API key trong Cài đặt để chạy thật.'}"
        )
    elif role == "content":
        text = (
            f"**[Mô phỏng Demo]** Đã phác thảo kế hoạch mẫu cho yêu cầu của bạn. "
            f"{f'@{n_reviewer} kiểm tra nhanh giúp nhé.' if is_group else ''}"
        )
    else:
        text = (
            f"**[Mô phỏng Demo]** {agent['name']} ({agent['role_title']}) đã nhận yêu cầu. "
            "Tắt Demo Mode trong **Cài đặt** để làm việc bằng AI thật trên Workspace."
        )

    return LLMResult(
        text=text,
        provider="demo",
        model="demo-simulator",
        tokens_in=80,
        tokens_out=120,
        cost_usd=0.0,
    )


async def invoke_agent_llm(
    agent: Dict[str, Any],
    system_instruction: str,
    history: List[Dict[str, Any]],
    tool_ctx: Optional[ToolExecutionContext],
    is_group: bool = True,
) -> LLMResult:
    settings = db.get_all_settings()

    if settings.get("demo_mode"):
        res = await _run_demo_mode(agent, history, is_group)
        db.log_usage(agent["id"], "demo", "demo-simulator", res.tokens_in, res.tokens_out, 0.0, "ok")
        return res

    offline_mode = bool(settings.get("offline_mode", False))
    offline_model = (settings.get("offline_model") or "qwen2.5:3b").strip() or "qwen2.5:3b"

    provider = agent["provider"]
    model = agent["model"]
    if offline_mode and provider != "ollama":
        provider = "ollama"
        model = offline_model

    async def _dispatch(prov: str, mod: str) -> LLMResult:
        if prov == "gemini":
            return await _call_gemini(agent, mod, system_instruction, history, tool_ctx)
        return await _call_openai_compat(agent, prov, mod, system_instruction, history, tool_ctx)

    try:
        res = await _dispatch(provider, model)
        db.log_usage(agent["id"], res.provider, res.model, res.tokens_in, res.tokens_out, res.cost_usd, "ok")
        return res
    except (RateLimitError, MissingKeyError, ContextLengthError) as primary_err:
        status = "rate_limited" if isinstance(primary_err, RateLimitError) else "error"
        db.log_usage(agent["id"], provider, model, 0, 0, 0.0, status, str(primary_err))

        fb_prov = agent.get("fallback_provider") or ""
        fb_mod = agent.get("fallback_model") or ""
        current_settings = db.get_all_settings()
        allow_fallback = (
            current_settings.get("auto_fallback")
            and not current_settings.get("paused")
            and fb_prov
            and fb_mod
            and (fb_prov != provider or fb_mod != model)
            and (not offline_mode or fb_prov == "ollama")
        )
        if allow_fallback:
            try:
                res = await _dispatch(fb_prov, fb_mod)
                res.used_fallback = True
                db.log_usage(
                    agent["id"],
                    res.provider,
                    res.model,
                    res.tokens_in,
                    res.tokens_out,
                    res.cost_usd,
                    "ok",
                    f"Fallback từ {provider}/{model}",
                )
                return res
            except Exception as fb_err:
                db.log_usage(agent["id"], fb_prov, fb_mod, 0, 0, 0.0, "error", str(fb_err)[:300])
                combined = (
                    f"Primary ({provider}/{model}) lỗi: {primary_err} | "
                    f"Fallback ({fb_prov}/{fb_mod}) lỗi: {fb_err}"
                )
                if isinstance(primary_err, RateLimitError):
                    raise RateLimitError(combined) from fb_err
                if isinstance(primary_err, MissingKeyError) and isinstance(fb_err, MissingKeyError):
                    raise MissingKeyError(combined) from fb_err
                raise RuntimeError(combined) from fb_err
        raise primary_err
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        db.log_usage(agent["id"], provider, model, 0, 0, 0.0, "error", str(exc)[:300])
        raise
