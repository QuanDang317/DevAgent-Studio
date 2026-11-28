import asyncio
import ctypes
import importlib.util
import inspect
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from backend.security import build_sanitized_subprocess_env
from backend.tools import _resolve_safe_path, kill_process_tree

_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_PROCESS_SET_QUOTA = 0x0100
_PROCESS_TERMINATE = 0x0001

if os.name == "nt":
    from ctypes import wintypes

    class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_uint64),
            ("WriteOperationCount", ctypes.c_uint64),
            ("OtherOperationCount", ctypes.c_uint64),
            ("ReadTransferCount", ctypes.c_uint64),
            ("WriteTransferCount", ctypes.c_uint64),
            ("OtherTransferCount", ctypes.c_uint64),
        ]

    class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", _IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]


def create_windows_job_object() -> Optional[int]:
    """Create a Windows Job Object configured with KILL_ON_JOB_CLOSE, returning HANDLE or None."""
    if os.name != "nt":
        return None
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        kernel32.CreateJobObjectW.restype = ctypes.c_void_p
        kernel32.SetInformationJobObject.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_uint32,
        ]
        kernel32.SetInformationJobObject.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int

        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return None

        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = kernel32.SetInformationJobObject(
            job,
            _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        if not ok:
            kernel32.CloseHandle(job)
            return None
        return int(job)
    except Exception:
        return None


def _assign_pid_to_job(job_handle: Optional[int], pid: int) -> bool:
    if os.name != "nt" or not job_handle or not pid:
        return False
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        kernel32.AssignProcessToJobObject.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]

        proc_handle = kernel32.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, int(pid))
        if not proc_handle:
            return False
        try:
            return bool(kernel32.AssignProcessToJobObject(ctypes.c_void_p(job_handle), proc_handle))
        finally:
            kernel32.CloseHandle(proc_handle)
    except Exception:
        return False


def _close_job_object(job_handle: Optional[int]) -> None:
    if os.name != "nt" or not job_handle:
        return
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle(ctypes.c_void_p(job_handle))
    except Exception:
        pass


def _find_python_executable(ws: Path) -> str:
    candidates = [
        ws / ".venv" / "Scripts" / "python.exe",
        ws / ".venv" / "bin" / "python",
        ws / "venv" / "Scripts" / "python.exe",
        ws / "venv" / "bin" / "python",
        ws / "backend" / ".venv" / "Scripts" / "python.exe",
        ws / "backend" / ".venv" / "bin" / "python",
    ]
    for cand in candidates:
        if cand.exists() and cand.is_file():
            return str(cand)
    return sys.executable


def _has_pytest(python_exe: str, ws: Path) -> bool:
    py_path = Path(python_exe)
    bin_dir = py_path.parent
    if (bin_dir / "pytest.exe").exists() or (bin_dir / "pytest").exists():
        return True
    venv_root = bin_dir.parent
    if (venv_root / "Lib" / "site-packages" / "pytest").exists():
        return True
    if Path(python_exe).resolve() == Path(sys.executable).resolve():
        if importlib.util.find_spec("pytest") is not None:
            return True
    for cfg_name in ("pytest.ini", "pyproject.toml"):
        cfg = ws / cfg_name
        if cfg.exists() and cfg.is_file():
            try:
                if "pytest" in cfg.read_text(encoding="utf-8", errors="replace").lower():
                    return True
            except OSError:
                pass
    return False


def _has_test_files(test_dir: Path) -> bool:
    if not test_dir.exists() or not test_dir.is_dir():
        return False
    return any(test_dir.rglob("test_*.py"))


def detect_test_commands(workspace: Path) -> List[Dict[str, Any]]:
    """Auto-detect available Python and Node/TypeScript test & typecheck commands in workspace."""
    ws = workspace.resolve()
    commands: List[Dict[str, Any]] = []

    py_exe = _find_python_executable(ws)
    tests_rel: Optional[str] = None
    for candidate_rel in ("tests", "backend/tests"):
        if _has_test_files(ws / candidate_rel):
            tests_rel = candidate_rel
            break

    if tests_rel:
        unittest_argv = [py_exe, "-m", "unittest", "discover", "-s", tests_rel, "-v"]
        commands.append(
            {
                "id": "python-unittest",
                "label": f"Python unittest ({tests_rel})",
                "stack": "python",
                "argv": unittest_argv,
                "cwd": str(ws),
                "display_cmd": " ".join(unittest_argv),
            }
        )

    if tests_rel and _has_pytest(py_exe, ws):
        pytest_argv = [py_exe, "-m", "pytest", "-q", "-p", "no:cacheprovider", tests_rel]
        commands.append(
            {
                "id": "python-pytest",
                "label": f"Python pytest ({tests_rel})",
                "stack": "python",
                "argv": pytest_argv,
                "cwd": str(ws),
                "display_cmd": " ".join(pytest_argv),
            }
        )
    elif _has_pytest(py_exe, ws) and any(ws.glob("test_*.py")):
        pytest_argv = [py_exe, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
        commands.append(
            {
                "id": "python-pytest",
                "label": "Python pytest",
                "stack": "python",
                "argv": pytest_argv,
                "cwd": str(ws),
                "display_cmd": " ".join(pytest_argv),
            }
        )

    npx_cmd = "npx.cmd" if os.name == "nt" else "npx"
    npm_cmd = "npm.cmd" if os.name == "nt" else "npm"

    node_dirs: List[Path] = []
    for candidate_dir in (ws, ws / "frontend"):
        if candidate_dir.exists() and candidate_dir.is_dir():
            node_dirs.append(candidate_dir)

    seen_ids = {c["id"] for c in commands}
    for nd in node_dirs:
        suffix_label = f" ({nd.name})" if nd != ws else ""
        if (nd / "tsconfig.json").exists():
            cmd_id = "ts-typecheck" if "ts-typecheck" not in seen_ids else f"{nd.name}-ts-typecheck"
            seen_ids.add(cmd_id)
            tsc_argv = [npx_cmd, "tsc", "--noEmit"]
            commands.append(
                {
                    "id": cmd_id,
                    "label": f"TypeScript check{suffix_label}",
                    "stack": "node",
                    "argv": tsc_argv,
                    "cwd": str(nd),
                    "display_cmd": " ".join(tsc_argv),
                }
            )

        pkg_json = nd / "package.json"
        if pkg_json.exists() and pkg_json.is_file():
            try:
                pkg_data = json.loads(pkg_json.read_text(encoding="utf-8", errors="replace"))
                scripts = pkg_data.get("scripts") or {}
                test_script = str(scripts.get("test") or "").strip()
                if test_script and "no test specified" not in test_script.lower():
                    cmd_id = "npm-test" if "npm-test" not in seen_ids else f"{nd.name}-npm-test"
                    seen_ids.add(cmd_id)
                    npm_argv = [npm_cmd, "test"]
                    commands.append(
                        {
                            "id": cmd_id,
                            "label": f"npm test{suffix_label}",
                            "stack": "node",
                            "argv": npm_argv,
                            "cwd": str(nd),
                            "display_cmd": " ".join(npm_argv),
                        }
                    )
            except (OSError, ValueError, TypeError):
                pass

    return commands


def _parse_test_summary(command_id: str, exit_code: int, output: str) -> Dict[str, Any]:
    passed = 0
    failed = 0
    summary = ""

    if "unittest" in command_id:
        ran_m = re.search(r"Ran\s+(\d+)\s+tests?\s+in\s+([\d.]+)s", output)
        total = int(ran_m.group(1)) if ran_m else 0
        fail_m = re.search(
            r"FAILED\s*\((?:failures=(\d+))?(?:,\s*)?(?:errors=(\d+))?(?:,\s*skipped=(\d+))?\)",
            output,
        )
        if fail_m:
            f_cnt = int(fail_m.group(1) or 0)
            e_cnt = int(fail_m.group(2) or 0)
            failed = f_cnt + e_cnt
            passed = max(0, total - failed)
            summary = f"FAILED: {failed} lỗi / {total} tests"
        elif exit_code == 0 and re.search(r"^OK(?:\s|\(|$)", output, re.MULTILINE):
            passed = total
            failed = 0
            summary = f"OK: {passed}/{total} tests đạt"
        else:
            failed = 1 if exit_code != 0 else 0
            passed = total if exit_code == 0 else max(0, total - failed)
            summary = f"Kết thúc với mã {exit_code} ({total} tests)"
    elif "pytest" in command_id:
        p_m = re.search(r"(\d+)\s+passed", output)
        f_m = re.search(r"(\d+)\s+failed", output)
        e_m = re.search(r"(\d+)\s+errors?", output)
        passed = int(p_m.group(1)) if p_m else 0
        failed = (int(f_m.group(1)) if f_m else 0) + (int(e_m.group(1)) if e_m else 0)
        if exit_code != 0 and failed == 0:
            failed = 1
        summary = f"{passed} passed, {failed} failed"
    elif "ts-typecheck" in command_id:
        ts_errors = len(re.findall(r"error\s+TS\d+", output))
        if exit_code == 0:
            passed = 1
            failed = 0
            summary = "TypeScript typecheck đạt (0 lỗi)"
        else:
            passed = 0
            failed = ts_errors or 1
            summary = f"TypeScript typecheck lỗi ({failed} lỗi)"
    else:
        if exit_code == 0:
            passed = 1
            failed = 0
            summary = "Test suite đạt (exit code 0)"
        else:
            passed = 0
            failed = 1
            summary = f"Test suite thất bại (exit code {exit_code})"

    return {"passed": passed, "failed": failed, "summary": summary}


async def run_project_tests(
    workspace: Path,
    command_id: Optional[str] = None,
    custom_target: str = "",
    timeout: float = 45.0,
    progress_cb: Optional[Callable[[str], Any]] = None,
) -> Dict[str, Any]:
    """Detect and run project tests/typechecks safely without shell=True and without zombie processes."""
    ws = workspace.resolve()
    detected = detect_test_commands(ws)
    available_summary = [{"id": c["id"], "label": c["label"], "stack": c["stack"]} for c in detected]

    if not detected:
        return {
            "ok": False,
            "detected": False,
            "error": "Không tìm thấy bộ test nào (pytest/unittest/tsc/npm test) trong Workspace.",
            "commands": [],
        }

    chosen: Optional[Dict[str, Any]] = None
    if command_id:
        for item in detected:
            if item["id"] == command_id:
                chosen = dict(item)
                break
        if chosen is None:
            return {
                "ok": False,
                "detected": True,
                "error": f"Không tìm thấy command_id '{command_id}'.",
                "available_commands": available_summary,
            }
    else:
        chosen = dict(detected[0])

    argv = list(chosen["argv"])
    cmd_cwd = Path(chosen["cwd"])

    target_clean = (custom_target or "").strip()
    if target_clean:
        resolved_target = _resolve_safe_path(target_clean, workspace_override=ws)
        if not resolved_target.exists():
            raise FileNotFoundError(f"Không tìm thấy custom_target: {custom_target}")
        try:
            rel_arg = resolved_target.relative_to(cmd_cwd).as_posix()
        except ValueError:
            rel_arg = resolved_target.relative_to(ws).as_posix()

        if chosen["id"] == "python-unittest":
            py_exe = argv[0]
            if resolved_target.is_dir():
                argv = [py_exe, "-m", "unittest", "discover", "-s", rel_arg, "-v"]
            else:
                argv = [py_exe, "-m", "unittest", rel_arg, "-v"]
        elif chosen["id"] == "python-pytest":
            py_exe = argv[0]
            argv = [py_exe, "-m", "pytest", "-q", "-p", "no:cacheprovider", rel_arg]
        else:
            argv.append(rel_arg)

    display_cmd = " ".join(argv)
    if progress_cb:
        cb_res = progress_cb(f"Đang chạy {chosen['label']}...")
        if inspect.isawaitable(cb_res):
            await cb_res

    env = build_sanitized_subprocess_env()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    run_timeout = min(max(float(timeout), 1.0), 300.0)

    job_handle = create_windows_job_object()
    proc: Optional[asyncio.subprocess.Process] = None
    t0 = time.monotonic()
    timed_out = False

    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=str(cmd_cwd),
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _assign_pid_to_job(job_handle, proc.pid)

        try:
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=run_timeout)
        except asyncio.TimeoutError:
            timed_out = True
            _close_job_object(job_handle)
            job_handle = None
            await kill_process_tree(proc)
            stdout_b, stderr_b = b"", b""
        except asyncio.CancelledError:
            _close_job_object(job_handle)
            job_handle = None
            await kill_process_tree(proc)
            raise
    finally:
        _close_job_object(job_handle)

    duration_ms = int((time.monotonic() - t0) * 1000)

    if timed_out:
        return {
            "ok": False,
            "detected": True,
            "command_id": chosen["id"],
            "label": chosen["label"],
            "display_cmd": display_cmd,
            "exit_code": -1,
            "duration_ms": duration_ms,
            "passed": 0,
            "failed": 1,
            "summary": f"Quá thời gian ({run_timeout:.0f}s) và đã dừng tiến trình test.",
            "output": f"Timeout after {run_timeout:.0f}s running: {display_cmd}",
            "available_commands": available_summary,
        }

    assert proc is not None
    exit_code = int(proc.returncode or 0)
    out_str = stdout_b.decode("utf-8", errors="replace")
    err_str = stderr_b.decode("utf-8", errors="replace")
    combined = "\n".join(part for part in (out_str.strip(), err_str.strip()) if part)
    parsed = _parse_test_summary(chosen["id"], exit_code, combined)

    return {
        "ok": exit_code == 0,
        "detected": True,
        "command_id": chosen["id"],
        "label": chosen["label"],
        "display_cmd": display_cmd,
        "exit_code": exit_code,
        "duration_ms": duration_ms,
        "passed": parsed["passed"],
        "failed": parsed["failed"],
        "summary": parsed["summary"],
        "output": combined[-8000:],
        "available_commands": available_summary,
    }
