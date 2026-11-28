import asyncio
import codecs
import os
import re
from pathlib import Path
from fastapi import WebSocket, WebSocketDisconnect

from backend import database as db
from backend.config import get_workspace_dir
from backend.security import build_sanitized_subprocess_env, verify_websocket_auth
from backend.test_runner import (
    _assign_pid_to_job,
    _close_job_object,
    create_windows_job_object,
)
from backend.tools import DANGEROUS_PATTERNS, kill_process_tree


def _format_cwd_label(cwd: Path, ws_root: Path, unrestricted: bool) -> str:
    if unrestricted:
        return str(cwd)
    try:
        rel = cwd.relative_to(ws_root)
        return "." if str(rel) == "." else str(rel).replace("\\", "/")
    except ValueError:
        return str(cwd)


async def handle_terminal_ws(websocket: WebSocket) -> None:
    """Interactive Workspace terminal over WebSocket with Origin/Token auth & sanitized env."""
    if not await verify_websocket_auth(websocket, require_token=True):
        return

    await websocket.accept()
    ws_root = get_workspace_dir().resolve()
    cwd = ws_root
    current_proc: asyncio.subprocess.Process | None = None
    current_job_handle: int | None = None
    runner_task: asyncio.Task | None = None
    stream_tasks: list[asyncio.Task] = []
    killed_by_user = False
    send_lock = asyncio.Lock()

    def _release_job_handle() -> None:
        nonlocal current_job_handle
        if current_job_handle is not None:
            _close_job_object(current_job_handle)
            current_job_handle = None

    def _cancel_stream_tasks() -> None:
        for task in stream_tasks:
            if not task.done():
                task.cancel()

    async def _send_msg(data: dict) -> None:
        async with send_lock:
            await websocket.send_json(data)

    settings = db.get_all_settings()
    unrestricted = bool(settings.get("terminal_unrestricted", False))

    await _send_msg(
        {
            "type": "info",
            "data": (
                f"Crew Studio Terminal ({'Full PC' if unrestricted else 'Trong dự án'}) • Đã xác thực phiên\n"
                f"Thư mục hiện tại: {ws_root}\n"
                "Lưu ý: API keys được ẩn khỏi môi trường lệnh con để bảo mật.\n"
            ),
            "cwd": _format_cwd_label(cwd, ws_root, unrestricted),
            "unrestricted": unrestricted,
        }
    )

    async def _stream(stream: asyncio.StreamReader | None, stream_type: str) -> None:
        if not stream:
            return
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        while True:
            chunk = await stream.read(1024)
            if not chunk:
                tail = decoder.decode(b"", final=True)
                if tail:
                    await _send_msg({"type": stream_type, "data": tail})
                break
            text = decoder.decode(chunk, final=False)
            if text:
                await _send_msg({"type": stream_type, "data": text})

    async def _run_command(cmd: str, run_cwd: Path, run_ws_root: Path, run_unrestricted: bool) -> None:
        nonlocal current_proc, current_job_handle, killed_by_user, stream_tasks
        safe_env = build_sanitized_subprocess_env()
        killed_by_user = False
        current_job_handle = create_windows_job_object()
        stdout_task: asyncio.Task | None = None
        stderr_task: asyncio.Task | None = None
        wait_task: asyncio.Task | None = None
        try:
            if os.name == "nt":
                full_args = ["powershell", "-NoProfile", "-Command", cmd]
                current_proc = await asyncio.create_subprocess_exec(
                    *full_args,
                    cwd=str(run_cwd),
                    env=safe_env,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
            else:
                current_proc = await asyncio.create_subprocess_shell(
                    cmd,
                    cwd=str(run_cwd),
                    env=safe_env,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
            _assign_pid_to_job(current_job_handle, current_proc.pid)

            stdout_task = asyncio.create_task(_stream(current_proc.stdout, "stdout"))
            stderr_task = asyncio.create_task(_stream(current_proc.stderr, "stderr"))
            stream_tasks = [stdout_task, stderr_task]
            wait_task = asyncio.create_task(current_proc.wait())

            try:
                await asyncio.wait_for(
                    asyncio.gather(
                        stdout_task,
                        stderr_task,
                        wait_task,
                        return_exceptions=True,
                    ),
                    timeout=60.0,
                )
            except asyncio.TimeoutError:
                _release_job_handle()
                _cancel_stream_tasks()
                if current_proc.returncode is None:
                    await kill_process_tree(current_proc)
                await asyncio.gather(stdout_task, stderr_task, wait_task, return_exceptions=True)
                await _send_msg(
                    {"type": "stderr", "data": "\nLệnh vượt quá 60 giây và đã tự dừng.\n"}
                )
            except asyncio.CancelledError:
                _release_job_handle()
                _cancel_stream_tasks()
                if not killed_by_user and current_proc.returncode is None:
                    await kill_process_tree(current_proc)
                await asyncio.gather(stdout_task, stderr_task, wait_task, return_exceptions=True)
                if not killed_by_user:
                    try:
                        await _send_msg({"type": "stderr", "data": "^C (Đã dừng tiến trình)\n"})
                    except Exception:
                        pass

            try:
                await _send_msg(
                    {
                        "type": "exit",
                        "code": current_proc.returncode,
                        "cwd": _format_cwd_label(run_cwd, run_ws_root, run_unrestricted),
                        "unrestricted": run_unrestricted,
                    }
                )
            except Exception:
                pass
        except Exception:
            _release_job_handle()
            _cancel_stream_tasks()
            if current_proc and current_proc.returncode is None:
                await kill_process_tree(current_proc)
        finally:
            _cancel_stream_tasks()
            stream_tasks = []
            _release_job_handle()
            current_proc = None

    try:
        while True:
            payload = await websocket.receive_json()
            if not isinstance(payload, dict):
                continue
            action = payload.get("type", "exec")

            if action == "ping":
                await _send_msg({"type": "pong"})
                continue

            settings = db.get_all_settings()
            unrestricted = bool(settings.get("terminal_unrestricted", False))
            latest_root = get_workspace_dir().resolve()
            if latest_root != ws_root:
                ws_root = latest_root
                cwd = ws_root
                await _send_msg(
                    {
                        "type": "info",
                        "data": f"\nĐã chuyển sang dự án mới: {ws_root}\n",
                        "cwd": _format_cwd_label(cwd, ws_root, unrestricted),
                        "unrestricted": unrestricted,
                    }
                )

            if action == "reset_cwd":
                ws_root = get_workspace_dir().resolve()
                cwd = ws_root
                await _send_msg(
                    {
                        "type": "info",
                        "data": f"\nThư mục làm việc: {ws_root}\n",
                        "cwd": _format_cwd_label(cwd, ws_root, unrestricted),
                        "unrestricted": unrestricted,
                    }
                )
                continue

            if action == "kill":
                had_active_run = bool(
                    (current_proc and current_proc.returncode is None)
                    or (runner_task and not runner_task.done())
                )
                if had_active_run:
                    killed_by_user = True
                had_job = current_job_handle is not None
                _release_job_handle()
                _cancel_stream_tasks()
                if had_job and current_proc and current_proc.returncode is None:
                    try:
                        await asyncio.wait_for(current_proc.wait(), timeout=0.2)
                    except asyncio.TimeoutError:
                        pass
                if current_proc and current_proc.returncode is None:
                    await kill_process_tree(current_proc)
                if had_active_run:
                    await _send_msg({"type": "stderr", "data": "^C (Đã dừng tiến trình)\n"})
                if runner_task and not runner_task.done():
                    try:
                        await asyncio.wait_for(runner_task, timeout=2.5)
                    except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
                        runner_task.cancel()
                        await asyncio.gather(runner_task, return_exceptions=True)
                continue

            if action != "exec":
                continue

            if runner_task and not runner_task.done():
                await _send_msg(
                    {"type": "stderr", "data": "Đang có lệnh chạy, hãy bấm Dừng (Kill) trước khi chạy lệnh mới.\n"}
                )
                continue

            cmd = str(payload.get("command", "")).strip()
            if not cmd:
                continue

            if cmd.lower() in ("cls", "clear"):
                await _send_msg({"type": "clear"})
                continue

            blocked = any(re.search(pat, cmd, re.IGNORECASE) for pat in DANGEROUS_PATTERNS)
            if blocked:
                await _send_msg(
                    {"type": "stderr", "data": "Lệnh này bị chặn để bảo vệ hệ thống.\n"}
                )
                continue

            if cmd.lower() == "cd" or cmd.lower().startswith("cd "):
                target_arg = cmd[2:].strip().strip('"').strip("'")
                if not target_arg:
                    await _send_msg(
                        {
                            "type": "stdout",
                            "data": f"{cwd}\n",
                            "cwd": _format_cwd_label(cwd, ws_root, unrestricted),
                            "unrestricted": unrestricted,
                        }
                    )
                    continue
                candidate = Path(target_arg).expanduser()
                new_dir = candidate.resolve() if candidate.is_absolute() else (cwd / candidate).resolve()

                if not unrestricted and not new_dir.is_relative_to(ws_root):
                    await _send_msg(
                        {
                            "type": "stderr",
                            "data": "Terminal đang khóa trong thư mục dự án. Đổi chế độ trong mục 'Đổi thư mục dự án' nếu cần.\n",
                        }
                    )
                    continue
                if not new_dir.exists() or not new_dir.is_dir():
                    await _send_msg(
                        {"type": "stderr", "data": f"Thư mục không tồn tại: {target_arg}\n"}
                    )
                    continue
                cwd = new_dir
                await _send_msg(
                    {
                        "type": "cwd",
                        "cwd": _format_cwd_label(cwd, ws_root, unrestricted),
                        "unrestricted": unrestricted,
                    }
                )
                continue

            if not unrestricted:
                if re.search(r"\.\.[/\\].*\.env\b", cmd, re.IGNORECASE) or re.search(
                    r"\b(set-location|push-location|sl)\b", cmd, re.IGNORECASE
                ):
                    await _send_msg(
                        {
                            "type": "stderr",
                            "data": "Lệnh bị chặn ở chế độ khóa trong dự án (không được truy cập ..\\.env hoặc chuyển thư mục bằng Set-Location/Push-Location/sl).\n",
                        }
                    )
                    continue

            runner_task = asyncio.create_task(_run_command(cmd, cwd, ws_root, unrestricted))

    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        _release_job_handle()
        _cancel_stream_tasks()
        if runner_task and not runner_task.done():
            runner_task.cancel()
            await asyncio.gather(runner_task, return_exceptions=True)
        if current_proc and current_proc.returncode is None:
            await kill_process_tree(current_proc)
