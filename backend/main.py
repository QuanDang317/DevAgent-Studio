import asyncio
import hashlib
import mimetypes
import os
import re
import string
import uuid
from contextlib import asynccontextmanager
from email import policy as email_policy
from email.parser import BytesParser
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import unquote, urlparse

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from backend import database as db
from backend import worktree_manager as wt
from backend.config import (
    MODEL_CATALOG,
    ROOT_DIR,
    get_default_workspace_dir,
    get_env_value,
    get_provider_status,
    get_secret_storage_info,
    get_workspace_dir,
    migrate_secrets_to_isolated_store,
    set_env_values,
)
from backend.data_pipeline import (
    compute_kpi_report,
    generate_periodic_report,
    run_etl_pipeline,
)
from backend.data_tools import profile_dataset, query_dataset_sql, run_data_script
from backend.job_worker import bg_worker
from backend.report_scheduler import (
    create_schedule,
    delete_schedule,
    ensure_scheduler_schema,
    get_schedule,
    list_schedules,
    report_scheduler,
    update_schedule,
)
from backend.media_tools import (
    generate_image,
    generate_speech_tts,
    get_media_capabilities,
    process_media_ffmpeg,
    transform_image,
)
from backend.models import (
    AgentCreate,
    AgentUpdate,
    ApiKeysUpdate,
    AppSettingsUpdate,
    DatasetProfileRequest,
    DatasetSqlRequest,
    EtlRunRequest,
    FileWriteRequest,
    MediaFfmpegRequest,
    MediaGenerateImageRequest,
    MediaTransformRequest,
    MediaTtsRequest,
    PeriodicReportRequest,
    ProjectMemoryCreate,
    ProjectMemoryUpdate,
    RagIndexRequest,
    RagSearchRequest,
    ReportScheduleCreate,
    ReportScheduleUpdate,
    RunApprovalRequest,
    RunMergeRequest,
    RunResumeRequest,
    RunRollbackRequest,
    RunTestsRequest,
    SendMessageRequest,
    TaskCreate,
    TaskUpdate,
    WorkflowTemplateCreate,
    WorkflowTemplateRunRequest,
    WorkflowTemplateUpdate,
    WorkspaceMkdirRequest,
    WorkspaceSelectRequest,
)
from backend.orchestrator import orchestrator
from backend.permission_engine import DEFAULT_ROLE_TOOLS, TOOL_CATALOG, record_audit_event
from backend.project_memory import compute_rel_file_sha256, record_memory, verify_workspace_memory
from backend.rag_service import ensure_rag_schema, get_rag_status, index_workspace, search_knowledge
from backend.workflow_templates import (
    create_template,
    delete_template,
    ensure_workflow_templates_schema,
    get_template,
    list_templates,
    render_template_prompt,
    update_template,
)
from backend.security import (
    SESSION_COOKIE_NAME,
    SESSION_TOKEN,
    _check_sec_fetch_site,
    get_allowed_origins,
    is_allowed_host,
    is_allowed_origin,
    verify_http_request,
    verify_websocket_auth,
)
from backend.terminal_ws import handle_terminal_ws
from backend.test_runner import detect_test_commands, run_project_tests
from backend.tools import (
    _infer_file_type,
    _resolve_safe_path,
    delete_workspace_file,
    list_workspace_tree,
    read_workspace_file,
    read_workspace_file_with_meta,
    write_workspace_file,
)
from backend.ws_manager import ws_manager

db.init_db()


@asynccontextmanager
async def lifespan(app: FastAPI):
    ensure_rag_schema()
    ensure_workflow_templates_schema()

    async def _handle_bg_run_tests(job: Dict[str, Any], report_progress) -> Dict[str, Any]:
        payload = job.get("payload") or {}
        ws = Path(job.get("workspace_path") or str(get_workspace_dir()))
        run_id = job.get("run_id") or ""
        await report_progress(15, "Đang phát hiện bộ kiểm thử...")
        res = await run_project_tests(
            ws,
            command_id=payload.get("command_id"),
            custom_target=str(payload.get("custom_target", "")),
            progress_cb=lambda msg: report_progress(55, msg),
        )
        if run_id:
            db.update_job(run_id, test_summary=res)
            db.add_job_step(
                run_id,
                "test",
                f"Kết quả kiểm thử ({res.get('command_id', 'auto')})",
                res.get("summary") or res.get("error", ""),
                status="ok" if res.get("ok") else "error",
            )
            updated = db.get_run_with_steps(run_id)
            if updated:
                await ws_manager.broadcast("job_updated", updated)
        return res

    async def _handle_bg_rag_index(job: Dict[str, Any], report_progress) -> Dict[str, Any]:
        payload = job.get("payload") or {}
        ws = Path(job.get("workspace_path") or str(get_workspace_dir()))
        use_embeddings = bool(payload.get("use_embeddings", True))
        cancel_event = bg_worker.get_cancel_event(job["id"])
        loop = asyncio.get_running_loop()

        def _sync_progress(pct: int, msg: str) -> None:
            if loop.is_closed():
                return
            coro = report_progress(pct, msg)
            try:
                asyncio.run_coroutine_threadsafe(coro, loop)
            except Exception:
                coro.close()

        return await asyncio.to_thread(
            index_workspace,
            ws,
            use_embeddings=use_embeddings,
            progress_cb=_sync_progress,
            cancel_event=cancel_event,
        )

    async def _handle_bg_data_script(job: Dict[str, Any], report_progress) -> Dict[str, Any]:
        payload = job.get("payload") or {}
        ws = Path(job.get("workspace_path") or str(get_workspace_dir()))
        script_path = str(payload.get("script_path", "")).strip()
        timeout = float(payload.get("timeout", 90.0) or 90.0)
        await report_progress(15, f"Đang chạy script {script_path}...")
        res = await run_data_script(
            script_path,
            timeout=timeout,
            workspace_override=ws,
            progress_cb=lambda msg: report_progress(55, msg),
        )
        if res.get("generated_artifacts"):
            await ws_manager.broadcast("files_updated", {"script": script_path})
        return res

    bg_worker.register_handler("run_tests", _handle_bg_run_tests)
    bg_worker.register_handler("rag_index", _handle_bg_rag_index)
    bg_worker.register_handler("data_script", _handle_bg_data_script)

    async def _handle_bg_media_ffmpeg(job: Dict[str, Any], report_progress) -> Dict[str, Any]:
        payload = job.get("payload") or {}
        ws = Path(job.get("workspace_path") or str(get_workspace_dir()))
        operation = str(payload.get("operation", "")).strip()
        input_files = [str(p) for p in (payload.get("input_files") or [])]
        output_path = str(payload.get("output_path", "")).strip()
        options = payload.get("options") if isinstance(payload.get("options"), dict) else {}
        await report_progress(15, f"Đang chạy FFmpeg ({operation})...")
        res = await process_media_ffmpeg(
            operation,
            input_files,
            output_path,
            options=options,
            workspace_override=ws,
            progress_cb=lambda msg: report_progress(55, msg),
        )
        if res.get("artifact"):
            await ws_manager.broadcast("files_updated", {"path": res["artifact"]["path"]})
        return res

    bg_worker.register_handler("media_ffmpeg", _handle_bg_media_ffmpeg)
    await bg_worker.start()
    ensure_scheduler_schema()
    report_scheduler.set_broadcaster(ws_manager.broadcast)
    await report_scheduler.start()
    try:
        yield
    finally:
        await report_scheduler.stop()
        await bg_worker.stop()


app = FastAPI(title="Crew Studio", version="1.2.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=list(get_allowed_origins()),
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "X-Session-Token"],
)


def _validate_ollama_base_url(raw_url: str) -> str:
    url = raw_url.strip()
    if not url:
        return url
    if any(ch in url for ch in ("\r", "\n")):
        raise HTTPException(status_code=400, detail="URL Ollama không hợp lệ.")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise HTTPException(status_code=400, detail="Ollama URL phải bắt đầu bằng http:// hoặc https:// và có hostname hợp lệ.")
    if parsed.username is not None or parsed.password is not None:
        raise HTTPException(status_code=400, detail="Ollama URL không được chứa thông tin đăng nhập (userinfo).")
    try:
        _ = parsed.port
    except ValueError:
        raise HTTPException(status_code=400, detail="Cổng (port) trong Ollama URL không hợp lệ.")
    host = parsed.hostname.lower()
    if get_env_value("ALLOW_REMOTE_OLLAMA", "0") != "1" and host not in {"localhost", "127.0.0.1", "::1"}:
        raise HTTPException(
            status_code=400,
            detail="Chỉ cho phép Ollama trên localhost/127.0.0.1 (đặt ALLOW_REMOTE_OLLAMA=1 nếu cần kết nối từ xa).",
        )
    return url


def _validate_workspace_path(target: Path) -> None:
    resolved = target.resolve()
    if resolved.parent == resolved:
        raise HTTPException(status_code=400, detail="Không thể chọn thư mục gốc ổ đĩa làm Workspace.")

    root_resolved = ROOT_DIR.resolve()
    ws_default_resolved = (ROOT_DIR / "workspace").resolve()
    if resolved == root_resolved:
        raise HTTPException(status_code=400, detail="Không thể chọn thư mục gốc ứng dụng Team-Agents làm Workspace.")
    if resolved.is_relative_to(root_resolved) and not resolved.is_relative_to(ws_default_resolved):
        raise HTTPException(
            status_code=400,
            detail="Không thể chọn thư mục nội bộ của hệ thống (backend/frontend/data). Hãy chọn thư mục 'workspace' hoặc dự án khác.",
        )

    blocked_roots: List[Path] = []
    if os.name == "nt":
        win_candidates = [
            os.environ.get("SystemRoot", r"C:\Windows"),
            os.environ.get("ProgramFiles", r"C:\Program Files"),
            os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
            os.environ.get("ProgramData", r"C:\ProgramData"),
            r"C:\Windows",
            r"C:\Program Files",
            r"C:\Program Files (x86)",
        ]
        for c in win_candidates:
            if c:
                blocked_roots.append(Path(c).resolve())
    else:
        for c in ("/etc", "/usr", "/bin", "/sbin", "/boot", "/dev", "/proc", "/sys", "/var", "/System", "/Library"):
            blocked_roots.append(Path(c).resolve())

    for b in blocked_roots:
        if resolved == b or resolved.is_relative_to(b):
            raise HTTPException(status_code=400, detail="Không thể chọn thư mục hệ thống làm Workspace.")


@app.get("/api/health")
def health() -> Dict[str, Any]:
    db_ok = True
    try:
        with db.get_conn() as conn:
            conn.execute("SELECT 1").fetchone()
    except Exception:
        db_ok = False
    return {
        "status": "ok" if db_ok else "degraded",
        "db_ok": db_ok,
        "worker_running": bg_worker.is_running,
        "workspace": str(get_workspace_dir()),
        "providers": get_provider_status(),
    }


@app.get("/api/auth/session")
def get_auth_session(request: Request, response: Response) -> Dict[str, Any]:
    if not is_allowed_host(request.headers.get("host")):
        raise HTTPException(status_code=403, detail="Host not allowed")
    origin = request.headers.get("origin")
    if origin and not is_allowed_origin(origin):
        raise HTTPException(status_code=403, detail="Origin not allowed")
    sec_err = _check_sec_fetch_site(request.headers.get("sec-fetch-site"), origin)
    if sec_err:
        raise HTTPException(status_code=403, detail=sec_err)
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=SESSION_TOKEN,
        httponly=True,
        samesite="strict",
    )
    return {"token": SESSION_TOKEN}


# ---------------- Models & Settings ----------------

@app.get("/api/models", dependencies=[Depends(verify_http_request)])
def get_models():
    return {"models": MODEL_CATALOG, "providers": get_provider_status()}


@app.get("/api/settings", dependencies=[Depends(verify_http_request)])
def get_settings():
    return {
        "settings": db.get_all_settings(),
        "providers": get_provider_status(),
        "workspace": str(get_workspace_dir()),
    }


@app.patch("/api/settings", dependencies=[Depends(verify_http_request)])
async def patch_settings(body: AppSettingsUpdate):
    updates = body.model_dump(exclude_none=True)
    updated = db.update_settings(updates)
    # Pause All immediately cancels and awaits all active agent runs
    if updates.get("paused") is True:
        await orchestrator.stop_all()
    await ws_manager.broadcast("settings_updated", updated)
    await ws_manager.broadcast("usage_updated", db.get_usage_summary())
    return {"settings": updated}


@app.post("/api/keys", dependencies=[Depends(verify_http_request)])
async def update_api_keys(body: ApiKeysUpdate):
    updates: Dict[str, str] = {}
    if body.gemini_api_key is not None:
        updates["GEMINI_API_KEY"] = body.gemini_api_key.strip()
    if body.groq_api_key is not None:
        updates["GROQ_API_KEY"] = body.groq_api_key.strip()
    if body.openrouter_api_key is not None:
        updates["OPENROUTER_API_KEY"] = body.openrouter_api_key.strip()
    if body.ollama_base_url is not None:
        updates["OLLAMA_BASE_URL"] = _validate_ollama_base_url(body.ollama_base_url)
    demo_disabled = False
    if updates:
        set_env_values(updates)
        if updates.get("GEMINI_API_KEY") or updates.get("GROQ_API_KEY") or updates.get("OPENROUTER_API_KEY"):
            db.update_settings({"demo_mode": False})
            demo_disabled = True
    status_data = get_provider_status()
    current_settings = db.get_all_settings()
    await ws_manager.broadcast("providers_updated", status_data)
    if demo_disabled:
        await ws_manager.broadcast("settings_updated", current_settings)
    return {"providers": status_data, "settings": current_settings}


# ---------------- Agents ----------------

@app.get("/api/agents", dependencies=[Depends(verify_http_request)])
def api_list_agents():
    return {"agents": db.list_agents()}


@app.post("/api/agents", dependencies=[Depends(verify_http_request)])
async def api_create_agent(body: AgentCreate):
    if db.get_agent(body.id):
        raise HTTPException(status_code=400, detail="ID agent này đã tồn tại.")
    ag = db.create_agent(body.model_dump())
    await ws_manager.broadcast("agents_updated", {"agents": db.list_agents(), "channels": db.list_channels()})
    return {"agent": ag}


@app.patch("/api/agents/{agent_id}", dependencies=[Depends(verify_http_request)])
async def api_update_agent(agent_id: str, body: AgentUpdate):
    ag = db.update_agent(agent_id, body.model_dump(exclude_none=True))
    if not ag:
        raise HTTPException(status_code=404, detail="Không tìm thấy agent.")
    await ws_manager.broadcast("agents_updated", {"agents": db.list_agents(), "channels": db.list_channels()})
    return {"agent": ag}


@app.delete("/api/agents/{agent_id}", dependencies=[Depends(verify_http_request)])
async def api_delete_agent(agent_id: str):
    ok = db.delete_agent(agent_id)
    if not ok:
        raise HTTPException(status_code=400, detail="Không thể xóa Team Leader hoặc agent không tồn tại.")
    await ws_manager.broadcast("agents_updated", {"agents": db.list_agents(), "channels": db.list_channels()})
    return {"ok": True}


# ---------------- Channels, Messages & Jobs ----------------

@app.get("/api/channels", dependencies=[Depends(verify_http_request)])
def api_list_channels():
    return {"channels": db.list_channels()}


@app.get("/api/jobs", dependencies=[Depends(verify_http_request)])
def api_list_jobs(channel_id: Optional[str] = None, limit: int = Query(default=30, ge=1, le=200)):
    return {"jobs": db.list_runs_with_steps(channel_id=channel_id, limit=limit)}


@app.get("/api/runs", dependencies=[Depends(verify_http_request)])
async def api_list_runs(channel_id: Optional[str] = None, limit: int = Query(default=30, ge=1, le=200)):
    def _load() -> List[Dict[str, Any]]:
        runs = db.list_runs_with_steps(channel_id=channel_id, limit=limit)
        for r in runs:
            wt_path = r.get("worktree_path")
            if wt_path and not r.get("merged") and Path(wt_path).exists():
                diff = wt.get_worktree_diff(wt_path, r.get("branch_name", ""))
                r["changed_files_count"] = len(diff.get("files", []))
                r["has_worktree"] = bool(diff.get("exists"))
            else:
                r["changed_files_count"] = 0
                r["has_worktree"] = False
        return runs

    return {"runs": await asyncio.to_thread(_load)}


@app.get("/api/runs/{run_id}", dependencies=[Depends(verify_http_request)])
async def api_get_run_detail(run_id: str):
    def _load():
        run = db.get_run_with_steps(run_id)
        if not run:
            return None, None, []
        diff = None
        wt_path = run.get("worktree_path")
        run_ws = Path(run["workspace_path"]) if run.get("workspace_path") else get_workspace_dir()
        if wt_path and not run.get("merged") and Path(wt_path).exists():
            diff = wt.get_worktree_diff(wt_path, run.get("branch_name", ""))
        elif run.get("snapshot_ref"):
            diff = wt.get_snapshot_diff(run_ws, run["snapshot_ref"])
        audit_logs = db.list_audit_logs(run_id=run_id, limit=100)
        return run, diff, audit_logs

    run, diff, audit_logs = await asyncio.to_thread(_load)
    if not run:
        raise HTTPException(status_code=404, detail="Không tìm thấy Run.")
    return {"run": run, "diff": diff, "audit_logs": audit_logs}


@app.post("/api/runs/{run_id}/rollback", dependencies=[Depends(verify_http_request)])
async def api_rollback_run_snapshot(run_id: str, body: Optional[RunRollbackRequest] = None):
    run = db.get_job(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Không tìm thấy Run.")
    snapshot_ref = (run.get("snapshot_ref") or "").strip()
    if not snapshot_ref:
        raise HTTPException(status_code=400, detail="Run này không có Git Snapshot để rollback.")
    run_ws = Path(run["workspace_path"]) if run.get("workspace_path") else get_workspace_dir()
    try:
        res = await asyncio.to_thread(wt.rollback_to_snapshot, run_ws, snapshot_ref)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=409, detail=str(exc))

    reason = (body.reason if body and body.reason else "").strip()
    detail_msg = f"{reason}\n{res.get('message', '')}".strip() if reason else res.get("message", "")
    db.add_job_step(run_id, "worktree", "Đã rollback Workspace về Git Snapshot", detail_msg)
    record_audit_event(
        tool_name="rollback_snapshot",
        risk_level="HIGH",
        decision="allow",
        run_id=run_id,
        agent_id="user",
        agent_name="User",
        arguments={"snapshot_ref": snapshot_ref, "reason": reason},
        result_status="ok",
        detail=res.get("message", ""),
    )
    updated = db.get_run_with_steps(run_id)
    if updated:
        await ws_manager.broadcast("job_updated", updated)
    await ws_manager.broadcast("files_updated", {"rollback_run": run_id})
    return {"result": res, "run": updated}


@app.post("/api/runs/{run_id}/approve", dependencies=[Depends(verify_http_request)])
async def api_approve_run(run_id: str, body: RunApprovalRequest):
    try:
        run = await orchestrator.approve_run(run_id, decision=body.decision, answer=body.answer)
        return {"run": run}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@app.post("/api/runs/{run_id}/resume", dependencies=[Depends(verify_http_request)])
async def api_resume_run(run_id: str, body: RunResumeRequest):
    try:
        run = await orchestrator.resume_run(run_id, instruction=body.instruction)
        return {"run": run}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@app.post("/api/runs/{run_id}/cancel", dependencies=[Depends(verify_http_request)])
async def api_cancel_run(run_id: str):
    run = await orchestrator.stop_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Không tìm thấy Run.")
    return {"run": run}


@app.post("/api/runs/{run_id}/merge", dependencies=[Depends(verify_http_request)])
async def api_merge_run_worktree(run_id: str, body: RunMergeRequest):
    run = db.get_job(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Không tìm thấy Run.")
    if not run.get("worktree_path") or not run.get("branch_name"):
        raise HTTPException(status_code=400, detail="Run này không có Git Worktree để merge.")
    run_ws = Path(run["workspace_path"]) if run.get("workspace_path") else get_workspace_dir()
    try:
        msg = (body.commit_message or "").strip() or f"feat: merge run {run_id[:8]} ({run.get('title', '')[:45]})"

        def _do_merge():
            res = wt.merge_run_worktree(
                run_ws,
                run["worktree_path"],
                run["branch_name"],
                msg,
                expected_base_sha=body.expected_base_sha,
                expected_diff_digest=body.expected_diff_digest,
            )
            db.update_job(run_id, status="completed", stage="completed", merged=True, worktree_path="", branch_name="")
            db.add_job_step(run_id, "worktree", f"Đã duyệt & Merge vào {res['merged_into']}", res["message"])
            return res, db.get_run_with_steps(run_id)

        result, updated = await asyncio.to_thread(_do_merge)
        if updated:
            await ws_manager.broadcast("job_updated", updated)
        await ws_manager.broadcast("files_updated", {"merged_run": run_id})
        return {"result": result, "run": updated}
    except Exception as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@app.post("/api/runs/{run_id}/discard", dependencies=[Depends(verify_http_request)])
async def api_discard_run_worktree(run_id: str):
    run = db.get_job(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Không tìm thấy Run.")
    if run.get("merged"):
        raise HTTPException(status_code=409, detail="Run này đã được merge, không thể Discard Worktree.")
    if run.get("status") == "cancelled" and not run.get("worktree_path") and not run.get("branch_name"):
        return {"run": db.get_run_with_steps(run_id)}

    run_ws = Path(run["workspace_path"]) if run.get("workspace_path") else get_workspace_dir()

    def _do_discard():
        wt_path = (run.get("worktree_path") or "").strip()
        branch_name = (run.get("branch_name") or "").strip()
        if wt_path or branch_name.startswith("crew/run-"):
            wt.discard_run_worktree(run_ws, wt_path, branch_name)
        db.update_job(
            run_id,
            status="cancelled",
            stage="cancelled",
            worktree_path="",
            branch_name="",
            error_message="Đã hủy nhánh thay đổi.",
        )
        db.add_job_step(run_id, "worktree", "Đã hủy bỏ nhánh Worktree (không merge)", status="rejected")
        return db.get_run_with_steps(run_id)

    try:
        updated = await asyncio.to_thread(_do_discard)
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    if updated:
        await ws_manager.broadcast("job_updated", updated)
    return {"run": updated}


@app.get("/api/channels/{channel_id}/messages", dependencies=[Depends(verify_http_request)])
def api_list_messages(channel_id: str, limit: int = Query(default=100, ge=1, le=500)):
    ch = db.get_channel(channel_id)
    if not ch:
        raise HTTPException(status_code=404, detail="Không tìm thấy kênh.")
    return {
        "channel": ch,
        "messages": db.list_messages(channel_id, limit=limit),
        "jobs": db.list_runs_with_steps(channel_id=channel_id, limit=5),
    }


@app.post("/api/channels/{channel_id}/messages", dependencies=[Depends(verify_http_request)])
async def api_send_message(channel_id: str, body: SendMessageRequest):
    try:
        msg = await orchestrator.handle_user_message(
            channel_id,
            body.content,
            user_name=body.user_name,
            workflow_type=body.workflow_type,
            use_worktree=body.use_worktree,
            attachments=body.attachments,
        )
        return {"message": msg}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/api/channels/{channel_id}/stop", dependencies=[Depends(verify_http_request)])
async def api_stop_channel(channel_id: str):
    await orchestrator.stop_channel(channel_id)
    return {"ok": True}


@app.delete("/api/channels/{channel_id}/messages", dependencies=[Depends(verify_http_request)])
async def api_clear_messages(channel_id: str):
    db.clear_channel_messages(channel_id)
    await ws_manager.broadcast("channel_cleared", {"channel_id": channel_id})
    return {"ok": True}


# ---------------- Tasks (Kanban) ----------------

@app.get("/api/tasks", dependencies=[Depends(verify_http_request)])
def api_list_tasks():
    return {"tasks": db.list_tasks()}


@app.post("/api/tasks", dependencies=[Depends(verify_http_request)])
async def api_create_task(body: TaskCreate):
    t = db.create_task(**body.model_dump())
    await ws_manager.broadcast("task_updated", t)
    return {"task": t}


@app.patch("/api/tasks/{task_id}", dependencies=[Depends(verify_http_request)])
async def api_update_task(task_id: str, body: TaskUpdate):
    t = db.update_task(task_id, body.model_dump(exclude_none=True))
    if not t:
        raise HTTPException(status_code=404, detail="Không tìm thấy task.")
    await ws_manager.broadcast("task_updated", t)
    return {"task": t}


@app.delete("/api/tasks/{task_id}", dependencies=[Depends(verify_http_request)])
async def api_delete_task(task_id: str):
    ok = db.delete_task(task_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Không tìm thấy task.")
    await ws_manager.broadcast("task_deleted", {"id": task_id})
    return {"ok": True}


# ---------------- Workspace Project Switcher ----------------

def _list_drives() -> List[str]:
    if os.name == "nt":
        drives = []
        for letter in string.ascii_uppercase:
            p = f"{letter}:\\"
            if os.path.exists(p):
                drives.append(p)
        return drives
    return ["/"]


def _get_workspace_info() -> Dict[str, Any]:
    current = str(get_workspace_dir())
    default_ws = str(get_default_workspace_dir())
    home = Path.home()
    desktop = home / "Desktop"
    documents = home / "Documents"
    settings = db.get_all_settings()
    recent = [p for p in settings.get("recent_workspaces", []) if Path(p).exists()]
    if current not in recent:
        recent = [current] + recent
    if default_ws not in recent:
        recent.append(default_ws)
    ws_path = Path(current)
    is_git = wt.is_git_repo(ws_path)
    return {
        "current": current,
        "current_name": ws_path.name or current,
        "default_workspace": default_ws,
        "desktop_dir": str(desktop) if desktop.exists() else str(home),
        "documents_dir": str(documents) if documents.exists() else str(home),
        "home_dir": str(home),
        "drives": _list_drives(),
        "recent": recent[:10],
        "terminal_unrestricted": bool(settings.get("terminal_unrestricted", False)),
        "is_git": is_git,
        "git_branch": wt.get_current_branch(ws_path) if is_git else "",
    }


@app.post("/api/workspace/git-init", dependencies=[Depends(verify_http_request)])
async def api_git_init_workspace():
    try:
        def _do_init():
            wt.init_git_repo(get_workspace_dir())
            return _get_workspace_info()

        info = await asyncio.to_thread(_do_init)
        await ws_manager.broadcast("workspace_changed", info)
        return info
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/workspace", dependencies=[Depends(verify_http_request)])
def api_get_workspace():
    return _get_workspace_info()


@app.get("/api/workspace/dirs", dependencies=[Depends(verify_http_request)])
def api_list_dirs(path: str = ""):
    target = Path(path).expanduser().resolve() if path.strip() else get_workspace_dir().resolve()
    if not target.exists() or not target.is_dir():
        raise HTTPException(status_code=404, detail=f"Thư mục không tồn tại: {path}")

    subdirs: List[Dict[str, Any]] = []
    try:
        for entry in sorted(target.iterdir(), key=lambda x: x.name.lower()):
            if entry.is_dir() and not entry.name.startswith("$"):
                subdirs.append(
                    {
                        "name": entry.name,
                        "path": str(entry),
                        "is_git": (entry / ".git").exists(),
                    }
                )
    except PermissionError:
        raise HTTPException(status_code=403, detail="Không có quyền đọc thư mục này.")

    parent = str(target.parent) if target.parent != target else ""
    return {
        "path": str(target),
        "parent": parent,
        "dirs": subdirs[:200],
    }


@app.post("/api/workspace/mkdir", dependencies=[Depends(verify_http_request)])
def api_mkdir_workspace(body: WorkspaceMkdirRequest):
    parent = Path(body.parent).expanduser().resolve()
    if not parent.exists() or not parent.is_dir():
        raise HTTPException(status_code=400, detail="Thư mục cha không tồn tại.")
    clean_name = body.name.strip().replace("/", "").replace("\\", "")
    if not clean_name or clean_name in (".", ".."):
        raise HTTPException(status_code=400, detail="Tên thư mục không hợp lệ.")
    new_dir = (parent / clean_name).resolve()
    if not new_dir.is_relative_to(parent):
        raise HTTPException(status_code=400, detail="Tên thư mục không hợp lệ.")
    _validate_workspace_path(new_dir)
    new_dir.mkdir(parents=True, exist_ok=True)
    return {"path": str(new_dir), "name": new_dir.name}


@app.post("/api/workspace", dependencies=[Depends(verify_http_request)])
async def api_select_workspace(body: WorkspaceSelectRequest):
    raw = body.path.strip()
    if not raw:
        raise HTTPException(status_code=400, detail="Đường dẫn không được để trống.")
    target = Path(raw).expanduser().resolve()
    _validate_workspace_path(target)

    def _apply_select() -> Dict[str, Any]:
        if not target.exists():
            if body.create_if_missing:
                target.mkdir(parents=True, exist_ok=True)
            else:
                raise FileNotFoundError(f"Thư mục không tồn tại: {raw}")
        if not target.is_dir():
            raise ValueError("Đường dẫn phải là một thư mục.")

        settings = db.get_all_settings()
        recent = [p for p in settings.get("recent_workspaces", []) if p != str(target) and Path(p).exists()]
        recent = [str(target)] + recent[:9]

        db.update_settings({"workspace_dir": str(target), "recent_workspaces": recent})
        set_env_values({"WORKSPACE_DIR": str(target)})
        return _get_workspace_info()

    try:
        info = await asyncio.to_thread(_apply_select)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    await ws_manager.broadcast("workspace_changed", info)
    await ws_manager.broadcast("files_updated", {"workspace": str(target)})
    return info


# ---------------- Workspace Files ----------------

@app.get("/api/files", dependencies=[Depends(verify_http_request)])
def api_list_files():
    return {"workspace": str(get_workspace_dir()), "files": list_workspace_tree()}


@app.get("/api/files/content", dependencies=[Depends(verify_http_request)])
def api_read_file(path: str):
    try:
        content, updated_at = read_workspace_file_with_meta(path)
        return {"path": path, "content": content, "updated_at": updated_at}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/files", dependencies=[Depends(verify_http_request)])
async def api_write_file(body: FileWriteRequest):
    try:
        meta = await asyncio.to_thread(
            write_workspace_file,
            body.path,
            body.content,
            body.expected_mtime,
            None,
            body.create_only,
        )
        await ws_manager.broadcast("files_updated", {"path": meta["path"]})
        return {"file": meta}
    except FileExistsError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.delete("/api/files", dependencies=[Depends(verify_http_request)])
async def api_delete_file(path: str):
    try:
        ok = await asyncio.to_thread(delete_workspace_file, path)
        if not ok:
            raise HTTPException(status_code=404, detail="File không tồn tại.")
        await ws_manager.broadcast("files_updated", {"path": path})
        return {"ok": True}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# ---------------- Tools, Security & Audit ----------------

@app.get("/api/tools", dependencies=[Depends(verify_http_request)])
def api_list_tools():
    return {
        "tools": list(TOOL_CATALOG.values()),
        "default_role_tools": DEFAULT_ROLE_TOOLS,
    }


@app.get("/api/security/status", dependencies=[Depends(verify_http_request)])
def api_security_status():
    return {
        "secret_storage": get_secret_storage_info(),
        "permission_tiers": {
            "LOW": "Tự động thực thi (chỉ đọc)",
            "MEDIUM": "Cho phép theo phạm vi Agent & Workspace",
            "HIGH": "Bắt buộc người dùng phê duyệt & ghi Audit Log",
        },
    }


@app.post("/api/security/migrate-secrets", dependencies=[Depends(verify_http_request)])
def api_migrate_secrets():
    res = migrate_secrets_to_isolated_store()
    return {**res, "secret_storage": get_secret_storage_info()}


@app.get("/api/audit", dependencies=[Depends(verify_http_request)])
def api_list_audit(run_id: Optional[str] = None, limit: int = Query(default=100, ge=1, le=500)):
    return {"logs": db.list_audit_logs(run_id=run_id, limit=limit)}


# ---------------- Automated Test Runner & Background Jobs ----------------

@app.get("/api/workspace/tests", dependencies=[Depends(verify_http_request)])
async def api_list_workspace_tests():
    cmds = await asyncio.to_thread(detect_test_commands, get_workspace_dir())
    return {
        "commands": [
            {
                "id": c["id"],
                "label": c["label"],
                "stack": c["stack"],
                "display_cmd": c["display_cmd"],
            }
            for c in cmds
        ]
    }


@app.post("/api/workspace/tests", dependencies=[Depends(verify_http_request)])
async def api_run_workspace_tests(body: RunTestsRequest):
    ws = get_workspace_dir()
    if body.async_queue:
        bg_job = await bg_worker.enqueue(
            "run_tests",
            f"Chạy kiểm thử ({body.command_id or 'auto'})",
            payload={"command_id": body.command_id, "custom_target": body.custom_target},
            workspace_path=str(ws),
        )
        return {"bg_job": bg_job}
    try:
        res = await run_project_tests(
            ws,
            command_id=body.command_id,
            custom_target=body.custom_target,
        )
        return {"test_result": res, "run": None}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/runs/{run_id}/tests", dependencies=[Depends(verify_http_request)])
async def api_run_tests_for_run(run_id: str, body: RunTestsRequest):
    run = db.get_job(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Không tìm thấy Run.")
    try:
        ws = orchestrator._resolve_job_workspace(run)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    if body.async_queue:
        bg_job = await bg_worker.enqueue(
            "run_tests",
            f"Chạy test cho Run {run_id[:8]}",
            payload={"command_id": body.command_id, "custom_target": body.custom_target},
            workspace_path=str(ws),
            run_id=run_id,
        )
        return {"bg_job": bg_job}
    try:
        res = await run_project_tests(
            ws,
            command_id=body.command_id,
            custom_target=body.custom_target,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    db.update_job(run_id, test_summary=res)
    db.add_job_step(
        run_id,
        "test",
        f"Chạy kiểm thử ({res.get('command_id', 'auto')})",
        res.get("summary") or res.get("error", ""),
        status="ok" if res.get("ok") else "error",
    )
    updated = db.get_run_with_steps(run_id)
    if updated:
        await ws_manager.broadcast("job_updated", updated)
    return {"test_result": res, "run": updated}


@app.get("/api/bg-jobs", dependencies=[Depends(verify_http_request)])
def api_list_bg_jobs(limit: int = Query(default=50, ge=1, le=200)):
    return {"jobs": db.list_bg_jobs(limit=limit)}


@app.post("/api/bg-jobs/{bg_id}/retry", dependencies=[Depends(verify_http_request)])
async def api_retry_bg_job(bg_id: str):
    existing = db.get_bg_job(bg_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Không tìm thấy tác vụ nền.")
    job = await bg_worker.retry(bg_id)
    if not job:
        raise HTTPException(
            status_code=400,
            detail="Chỉ có thể thử lại tác vụ ở trạng thái interrupted, failed hoặc cancelled.",
        )
    return {"job": job}


@app.post("/api/bg-jobs/{bg_id}/cancel", dependencies=[Depends(verify_http_request)])
async def api_cancel_bg_job(bg_id: str):
    job = await bg_worker.cancel(bg_id)
    if not job:
        raise HTTPException(status_code=404, detail="Không tìm thấy tác vụ nền.")
    return {"job": job}


# ---------------- Project Memory ----------------

@app.get("/api/memory", dependencies=[Depends(verify_http_request)])
def api_list_memory():
    ws = get_workspace_dir().resolve()
    return {"workspace": str(ws), "items": db.list_project_memory(str(ws))}


@app.post("/api/memory", dependencies=[Depends(verify_http_request)])
async def api_create_memory(body: ProjectMemoryCreate):
    ws = get_workspace_dir().resolve()
    item = await asyncio.to_thread(
        record_memory,
        ws,
        body.category,
        body.mem_key,
        body.title,
        body.content,
        source_ref=body.source_ref,
        status=body.status,
        created_by="user",
    )
    return {"item": item}


@app.patch("/api/memory/{item_id}", dependencies=[Depends(verify_http_request)])
async def api_update_memory(item_id: str, body: ProjectMemoryUpdate):
    updates = body.model_dump(exclude_none=True)
    if "source_ref" in updates:
        ws = get_workspace_dir().resolve()
        updates["source_sha256"] = (
            await asyncio.to_thread(compute_rel_file_sha256, ws, updates["source_ref"])
            if updates["source_ref"]
            else ""
        )
    item = db.update_project_memory(item_id, updates)
    if not item:
        raise HTTPException(status_code=404, detail="Không tìm thấy mục Project Memory.")
    return {"item": item}


@app.delete("/api/memory/{item_id}", dependencies=[Depends(verify_http_request)])
def api_delete_memory(item_id: str):
    ok = db.delete_project_memory(item_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Không tìm thấy mục Project Memory.")
    return {"ok": True}


@app.post("/api/memory/verify", dependencies=[Depends(verify_http_request)])
async def api_verify_memory():
    ws = get_workspace_dir().resolve()
    return await asyncio.to_thread(verify_workspace_memory, ws)


# ---------------- File Upload, Raw Serving & Sandboxed Preview ----------------

_MAX_UPLOAD_BYTES = 50 * 1024 * 1024
_SAFE_INLINE_EXTENSIONS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".svg",
    ".ico",
    ".bmp",
    ".pdf",
    ".mp3",
    ".wav",
    ".ogg",
    ".m4a",
    ".mp4",
    ".webm",
    ".txt",
    ".md",
    ".json",
    ".csv",
    ".log",
    ".yaml",
    ".yml",
    ".xml",
}
_DANGEROUS_INLINE_EXTENSIONS = {
    ".exe",
    ".bat",
    ".cmd",
    ".com",
    ".msi",
    ".ps1",
    ".vbs",
    ".scr",
    ".dll",
    ".pif",
    ".hta",
    ".jar",
    ".sh",
}
_PREVIEW_ALLOWED_EXTENSIONS = {".html", ".htm", ".svg"}
_PREVIEW_CSP = (
    "default-src 'self' 'unsafe-inline' 'unsafe-eval' data: blob:; "
    "connect-src 'none'; form-action 'none'; frame-ancestors 'self';"
)


def _sanitize_upload_filename(raw_name: str) -> str:
    decoded = unquote((raw_name or "").strip())
    base = Path(decoded.replace("\\", "/")).name
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", base).strip("._")
    if not cleaned:
        cleaned = "upload.bin"
    return cleaned[:160]


def _parse_upload_payload(content_type: str, raw_body: bytes, header_name: str) -> tuple[str, bytes, str]:
    if content_type.lower().startswith("multipart/form-data"):
        raw_mime = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin-1", errors="ignore") + raw_body
        msg = BytesParser(policy=email_policy.default).parsebytes(raw_mime)
        if msg.is_multipart():
            for part in msg.iter_parts():
                part_filename = part.get_filename()
                if part_filename or part.get_param("name", header="content-disposition") == "file":
                    data = part.get_payload(decode=True)
                    if data is None:
                        payload_str = part.get_payload()
                        data = payload_str.encode("utf-8") if isinstance(payload_str, str) else b""
                    return (
                        part_filename or header_name or "upload.bin",
                        data,
                        part.get_content_type() or "",
                    )
        raise HTTPException(status_code=400, detail="Không tìm thấy file trong dữ liệu multipart.")
    return (header_name or "upload.bin", raw_body, content_type.split(";")[0].strip())


@app.post("/api/files/upload", dependencies=[Depends(verify_http_request)])
async def api_upload_file(request: Request, filename: Optional[str] = None):
    content_length_raw = request.headers.get("content-length")
    if content_length_raw is not None:
        try:
            if int(content_length_raw.strip()) > _MAX_UPLOAD_BYTES:
                raise HTTPException(status_code=413, detail="Dung lượng file vượt quá giới hạn 50MB.")
        except ValueError:
            pass

    buf = bytearray()
    async for chunk in request.stream():
        if not chunk:
            continue
        if len(buf) + len(chunk) > _MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="Dung lượng file vượt quá giới hạn 50MB.")
        buf.extend(chunk)
    raw_body = bytes(buf)

    content_type = request.headers.get("content-type", "")
    header_name = request.headers.get("x-file-name") or filename or ""
    orig_name, file_bytes, part_ct = _parse_upload_payload(content_type, raw_body, header_name)
    if len(file_bytes) > _MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Dung lượng file vượt quá giới hạn 50MB.")

    safe_name = _sanitize_upload_filename(orig_name)
    ws = get_workspace_dir().resolve()
    short_id = uuid.uuid4().hex[:8]
    rel_path = f"_uploads/{short_id}_{safe_name}"

    try:
        target = _resolve_safe_path(rel_path, workspace_override=ws)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    def _save_bytes() -> tuple[str, float]:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(file_bytes)
        digest = hashlib.sha256(file_bytes).hexdigest()
        return digest, target.stat().st_mtime

    sha256, updated_at = await asyncio.to_thread(_save_bytes)
    guessed_mime, _ = mimetypes.guess_type(safe_name)
    mime_type = guessed_mime or part_ct or "application/octet-stream"

    try:
        upload_rec = db.create_upload(
            workspace_path=str(ws),
            original_name=orig_name or safe_name,
            stored_rel_path=rel_path,
            mime_type=mime_type,
            size_bytes=len(file_bytes),
            sha256=sha256,
        )
    except Exception:
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    artifact = {
        "filename": target.name,
        "path": rel_path,
        "size_bytes": len(file_bytes),
        "file_type": _infer_file_type(target.name),
        "updated_at": updated_at,
    }
    await ws_manager.broadcast("files_updated", {"path": rel_path})
    return {"upload": upload_rec, "artifact": artifact}


@app.get("/api/files/raw", dependencies=[Depends(verify_http_request)])
def api_raw_file(path: str):
    try:
        target = _resolve_safe_path(path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="Không tìm thấy file.")

    ext = target.suffix.lower()
    if ext in _DANGEROUS_INLINE_EXTENSIONS:
        return FileResponse(
            str(target),
            media_type="application/octet-stream",
            filename=target.name,
            content_disposition_type="attachment",
            headers={
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "no-store",
            },
        )

    guessed_mime, _ = mimetypes.guess_type(target.name)
    media_mime_overrides = {
        ".svg": "image/svg+xml",
        ".wav": "audio/wav",
        ".mp3": "audio/mpeg",
        ".ogg": "audio/ogg",
        ".m4a": "audio/mp4",
        ".mp4": "video/mp4",
        ".webm": "video/webm",
    }
    media_type = media_mime_overrides.get(ext) or guessed_mime or "application/octet-stream"
    disp = "inline" if ext in _SAFE_INLINE_EXTENSIONS else "attachment"
    headers = {
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-store",
    }
    if ext in {".svg", ".xml", ".xhtml", ".html", ".htm"}:
        headers["Content-Security-Policy"] = (
            "default-src 'none'; img-src data:; style-src 'unsafe-inline'; sandbox;"
        )
    return FileResponse(
        str(target),
        media_type=media_type,
        filename=None if disp == "inline" else target.name,
        content_disposition_type=disp,
        headers=headers,
    )


@app.get("/api/files/preview", dependencies=[Depends(verify_http_request)])
def api_preview_file(path: str):
    try:
        target = _resolve_safe_path(path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="Không tìm thấy file.")

    ext = target.suffix.lower()
    if ext not in _PREVIEW_ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail="Chỉ hỗ trợ preview sandbox cho file .html, .htm hoặc .svg.",
        )

    media_type = "image/svg+xml" if ext == ".svg" else "text/html"
    return FileResponse(
        str(target),
        media_type=media_type,
        headers={
            "Content-Security-Policy": _PREVIEW_CSP,
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


# ---------------- Usage & Quota ----------------

@app.get("/api/usage", dependencies=[Depends(verify_http_request)])
def api_usage():
    return db.get_usage_summary()


# ---------------- RAG & Data Intelligence ----------------

@app.get("/api/rag/status", dependencies=[Depends(verify_http_request)])
async def api_rag_status():
    return await asyncio.to_thread(get_rag_status, get_workspace_dir())


@app.post("/api/rag/index", dependencies=[Depends(verify_http_request)])
async def api_rag_index(body: Optional[RagIndexRequest] = None):
    req = body or RagIndexRequest()
    ws = get_workspace_dir()
    if req.async_queue:
        bg_job = await bg_worker.enqueue(
            "rag_index",
            "Lập chỉ mục RAG Workspace",
            payload={"use_embeddings": req.use_embeddings},
            workspace_path=str(ws),
        )
        return {"bg_job": bg_job}
    result = await asyncio.to_thread(index_workspace, ws, use_embeddings=req.use_embeddings)
    status_info = await asyncio.to_thread(get_rag_status, ws)
    return {"result": result, "status": status_info}


@app.post("/api/rag/search", dependencies=[Depends(verify_http_request)])
async def api_rag_search(body: RagSearchRequest):
    return await asyncio.to_thread(
        search_knowledge,
        get_workspace_dir(),
        body.query,
        body.top_k,
        body.file_filter,
        use_embeddings=body.use_embeddings,
    )


@app.post("/api/data/profile", dependencies=[Depends(verify_http_request)])
async def api_data_profile(body: DatasetProfileRequest):
    try:
        return await asyncio.to_thread(
            profile_dataset,
            body.path,
            body.sample_rows,
            body.sheet_name,
            get_workspace_dir(),
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/data/sql", dependencies=[Depends(verify_http_request)])
async def api_data_sql(body: DatasetSqlRequest):
    try:
        res = await asyncio.to_thread(
            query_dataset_sql,
            body.sql_query,
            body.dataset_path,
            body.sheet_name,
            body.export_rel_path,
            body.max_rows,
            get_workspace_dir(),
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if res.get("exported_artifact"):
        await ws_manager.broadcast("files_updated", {"path": res["exported_artifact"]["path"]})
    return res


# ---------------- Media & Multimodal Generation ----------------

@app.get("/api/media/status", dependencies=[Depends(verify_http_request)])
def api_media_status():
    return get_media_capabilities()


@app.post("/api/media/transform", dependencies=[Depends(verify_http_request)])
async def api_media_transform(body: MediaTransformRequest):
    try:
        res = await asyncio.to_thread(
            transform_image,
            body.input_path,
            body.output_path,
            body.action,
            body.params,
            get_workspace_dir(),
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if res.get("artifact"):
        await ws_manager.broadcast("files_updated", {"path": res["artifact"]["path"]})
    return res


@app.post("/api/media/generate-image", dependencies=[Depends(verify_http_request)])
async def api_media_generate_image(body: MediaGenerateImageRequest):
    try:
        res = await asyncio.to_thread(
            generate_image,
            body.prompt,
            body.output_path,
            body.aspect_ratio,
            body.reference_image_path,
            workspace_override=get_workspace_dir(),
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    if res.get("artifact"):
        await ws_manager.broadcast("files_updated", {"path": res["artifact"]["path"]})
    return res


@app.post("/api/media/tts", dependencies=[Depends(verify_http_request)])
async def api_media_tts(body: MediaTtsRequest):
    try:
        res = await asyncio.to_thread(
            generate_speech_tts,
            body.text,
            body.output_path,
            body.voice,
            body.style,
            workspace_override=get_workspace_dir(),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    if res.get("artifact"):
        await ws_manager.broadcast("files_updated", {"path": res["artifact"]["path"]})
    return res


@app.post("/api/media/ffmpeg", dependencies=[Depends(verify_http_request)])
async def api_media_ffmpeg(body: MediaFfmpegRequest):
    ws = get_workspace_dir()
    try:
        for inp in body.input_files:
            _resolve_safe_path(inp, workspace_override=ws)
        _resolve_safe_path(body.output_path, workspace_override=ws)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    if body.async_queue:
        bg_job = await bg_worker.enqueue(
            "media_ffmpeg",
            f"FFmpeg {body.operation}: {body.output_path}",
            payload={
                "operation": body.operation,
                "input_files": body.input_files,
                "output_path": body.output_path,
                "options": body.options,
            },
            workspace_path=str(ws),
        )
        return {"bg_job": bg_job}

    try:
        res = await process_media_ffmpeg(
            body.operation,
            body.input_files,
            body.output_path,
            options=body.options,
            workspace_override=ws,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if res.get("artifact"):
        await ws_manager.broadcast("files_updated", {"path": res["artifact"]["path"]})
    return {"result": res}


# ---------------- Workflow Templates ----------------

@app.get("/api/templates", dependencies=[Depends(verify_http_request)])
def api_list_templates():
    return {"templates": list_templates()}


@app.post("/api/templates", dependencies=[Depends(verify_http_request)])
def api_create_template(body: WorkflowTemplateCreate):
    try:
        tpl = create_template(
            name=body.name,
            description=body.description,
            workflow_type=body.workflow_type,
            use_worktree=body.use_worktree,
            prompt_template=body.prompt_template,
            steps=body.steps,
            category=body.category,
        )
        return {"template": tpl}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.patch("/api/templates/{tpl_id}", dependencies=[Depends(verify_http_request)])
def api_update_template(tpl_id: str, body: WorkflowTemplateUpdate):
    try:
        updated = update_template(tpl_id, body.model_dump(exclude_none=True))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not updated:
        raise HTTPException(status_code=404, detail="Không tìm thấy mẫu quy trình.")
    return {"template": updated}


@app.delete("/api/templates/{tpl_id}", dependencies=[Depends(verify_http_request)])
def api_delete_template(tpl_id: str):
    try:
        ok = delete_template(tpl_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not ok:
        raise HTTPException(status_code=404, detail="Không tìm thấy mẫu quy trình.")
    return {"ok": True}


@app.post("/api/templates/{tpl_id}/run", dependencies=[Depends(verify_http_request)])
async def api_run_template(tpl_id: str, body: WorkflowTemplateRunRequest):
    tpl = get_template(tpl_id)
    if not tpl:
        raise HTTPException(status_code=404, detail="Không tìm thấy mẫu quy trình.")
    rendered = render_template_prompt(tpl, body.goal, body.context_note)
    try:
        msg = await orchestrator.handle_user_message(
            body.channel_id,
            rendered,
            workflow_type=tpl["workflow_type"],
            use_worktree=bool(tpl["use_worktree"]),
            attachments=body.attachments,
        )
        return {"message": msg, "template": tpl}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


# ---------------- Relational Analytics ETL, KPI & Scheduled Auto-Reports ----------------

@app.post("/api/analytics/etl", dependencies=[Depends(verify_http_request)])
async def api_run_analytics_etl(body: EtlRunRequest):
    try:
        res = await asyncio.to_thread(
            run_etl_pipeline,
            get_workspace_dir(),
            body.raw_dir,
            body.warehouse_rel,
            body.auto_seed,
        )
        await ws_manager.broadcast("files_updated", {"warehouse": res["warehouse_path"]})
        return res
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/analytics/kpi", dependencies=[Depends(verify_http_request)])
async def api_get_analytics_kpi(
    period: str = Query(default="monthly"),
    warehouse_rel: str = Query(default="analytics/sales_warehouse.db"),
):
    try:
        return await asyncio.to_thread(compute_kpi_report, get_workspace_dir(), period, warehouse_rel)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/analytics/report", dependencies=[Depends(verify_http_request)])
async def api_generate_periodic_report(body: PeriodicReportRequest):
    try:
        res = await asyncio.to_thread(
            generate_periodic_report,
            get_workspace_dir(),
            body.period,
            body.formats,
            body.warehouse_rel,
            body.raw_dir,
            body.auto_etl,
            body.auto_seed,
            body.include_chart,
        )
        await ws_manager.broadcast(
            "files_updated",
            {"reports": [a["path"] for a in res.get("artifacts") or []]},
        )
        return res
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/schedules", dependencies=[Depends(verify_http_request)])
def api_list_schedules():
    return {"schedules": list_schedules()}


@app.post("/api/schedules", dependencies=[Depends(verify_http_request)])
async def api_create_schedule(body: ReportScheduleCreate):
    try:
        sched = create_schedule(
            name=body.name,
            period=body.period,
            run_hour=body.run_hour,
            run_minute=body.run_minute,
            day_of_week=body.day_of_week,
            day_of_month=body.day_of_month,
            formats=list(body.formats),
            warehouse_rel=body.warehouse_rel,
            raw_dir=body.raw_dir,
            auto_etl=body.auto_etl,
            enabled=body.enabled,
            workspace_path=str(get_workspace_dir()),
        )
        await ws_manager.broadcast("schedule_updated", sched)
        return {"schedule": sched}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.patch("/api/schedules/{schedule_id}", dependencies=[Depends(verify_http_request)])
async def api_update_schedule(schedule_id: str, body: ReportScheduleUpdate):
    try:
        sched = update_schedule(schedule_id, body.model_dump(exclude_none=True))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not sched:
        raise HTTPException(status_code=404, detail="Không tìm thấy lịch báo cáo.")
    await ws_manager.broadcast("schedule_updated", sched)
    return {"schedule": sched}


@app.delete("/api/schedules/{schedule_id}", dependencies=[Depends(verify_http_request)])
async def api_delete_schedule(schedule_id: str):
    if not delete_schedule(schedule_id):
        raise HTTPException(status_code=404, detail="Không tìm thấy lịch báo cáo.")
    await ws_manager.broadcast("schedule_deleted", {"id": schedule_id})
    return {"ok": True}


@app.post("/api/schedules/{schedule_id}/run-now", dependencies=[Depends(verify_http_request)])
async def api_run_schedule_now(schedule_id: str):
    if not get_schedule(schedule_id):
        raise HTTPException(status_code=404, detail="Không tìm thấy lịch báo cáo.")
    res = await report_scheduler.execute_schedule(schedule_id)
    if not res.get("ok"):
        raise HTTPException(status_code=500, detail=res.get("error") or "Lỗi chạy báo cáo định kỳ.")
    return res


# ---------------- WebSockets ----------------

@app.websocket("/ws/events")
async def ws_events(websocket: WebSocket):
    if not await verify_websocket_auth(websocket, require_token=True):
        return
    await ws_manager.connect(websocket)
    try:
        while True:
            try:
                data = await asyncio.wait_for(websocket.receive_text(), timeout=120.0)
                if data == "ping":
                    await asyncio.wait_for(websocket.send_text("pong"), timeout=3.0)
            except asyncio.TimeoutError:
                ok = await ws_manager.send_personal(websocket, "ping", {})
                if not ok:
                    break
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        await ws_manager.disconnect(websocket)


@app.websocket("/ws/terminal")
async def ws_terminal(websocket: WebSocket):
    await handle_terminal_ws(websocket)


# ---------------- Static Frontend (Production Build) ----------------

FRONTEND_DIST = ROOT_DIR / "frontend" / "dist"
if FRONTEND_DIST.exists():
    assets_dir = FRONTEND_DIST / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    @app.get("/{full_path:path}")
    async def serve_spa(full_path: str):
        if full_path.startswith("api/") or full_path.startswith("ws/"):
            raise HTTPException(status_code=404)
        candidate = (FRONTEND_DIST / full_path).resolve()
        if candidate.is_relative_to(FRONTEND_DIST.resolve()) and candidate.exists() and candidate.is_file():
            return FileResponse(str(candidate))
        resp = FileResponse(str(FRONTEND_DIST / "index.html"))
        resp.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=SESSION_TOKEN,
            httponly=True,
            samesite="strict",
        )
        return resp
