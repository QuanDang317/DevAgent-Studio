import asyncio
import logging
import threading
from contextlib import suppress
from typing import Any, Callable, Coroutine, Dict, Optional

from backend import database as db

logger = logging.getLogger(__name__)

JobHandler = Callable[
    [Dict[str, Any], Callable[[int, str], Coroutine[Any, Any, None]]],
    Coroutine[Any, Any, Dict[str, Any]],
]


class BackgroundJobWorker:
    """Async background job queue backed by SQLite with live WebSocket progress updates."""

    def __init__(self) -> None:
        self._handlers: Dict[str, JobHandler] = {}
        self._wake_event: Optional[asyncio.Event] = None
        self._loop_task: Optional[asyncio.Task[None]] = None
        self._current_task: Optional[asyncio.Task[Dict[str, Any]]] = None
        self._current_job_id: Optional[str] = None
        self._running: bool = False
        self._cancel_events: Dict[str, threading.Event] = {}

    @property
    def is_running(self) -> bool:
        return bool(self._running and self._loop_task is not None and not self._loop_task.done())

    def get_cancel_event(self, bg_id: str) -> threading.Event:
        ev = self._cancel_events.get(bg_id)
        if ev is None:
            ev = threading.Event()
            self._cancel_events[bg_id] = ev
        return ev

    def register_handler(self, job_type: str, handler: JobHandler) -> None:
        self._handlers[job_type] = handler

    async def start(self) -> None:
        if self._running and self._loop_task and not self._loop_task.done():
            return
        self._wake_event = asyncio.Event()
        self._running = True
        self._loop_task = asyncio.create_task(self._run_loop())

    async def stop(self) -> None:
        self._running = False
        for ev in self._cancel_events.values():
            ev.set()
        if self._wake_event is not None:
            self._wake_event.set()
        if self._current_task and not self._current_task.done():
            self._current_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await self._current_task
        if self._loop_task and not self._loop_task.done():
            self._loop_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await self._loop_task
        self._current_task = None
        self._current_job_id = None
        self._loop_task = None

    async def _broadcast(self, job_data: Optional[Dict[str, Any]]) -> None:
        if not job_data:
            return
        try:
            from backend.ws_manager import ws_manager

            await ws_manager.broadcast("bg_job_updated", job_data)
        except Exception:
            pass

    async def enqueue(
        self,
        job_type: str,
        title: str,
        payload: Optional[Dict[str, Any]] = None,
        workspace_path: str = "",
        run_id: str = "",
    ) -> Dict[str, Any]:
        job = db.create_bg_job(
            job_type=job_type,
            title=title,
            payload=payload,
            workspace_path=workspace_path,
            run_id=run_id,
        )
        await self._broadcast(job)
        if self._wake_event is not None:
            self._wake_event.set()
        return job

    async def retry(self, bg_id: str) -> Optional[Dict[str, Any]]:
        existing = db.get_bg_job(bg_id)
        if not existing:
            return None
        if existing.get("status") not in {"interrupted", "failed", "cancelled"}:
            return None
        updated = db.update_bg_job(
            bg_id,
            status="queued",
            progress=0,
            progress_message="",
            error_message="",
            result={},
        )
        await self._broadcast(updated)
        if self._wake_event is not None:
            self._wake_event.set()
        return updated

    async def cancel(self, bg_id: str) -> Optional[Dict[str, Any]]:
        existing = db.get_bg_job(bg_id)
        if not existing:
            return None
        ev = self._cancel_events.get(bg_id)
        if ev is not None:
            ev.set()
        if (
            self._current_job_id == bg_id
            and self._current_task is not None
            and not self._current_task.done()
        ):
            self._current_task.cancel()
        if existing.get("status") in {"queued", "interrupted", "running"}:
            updated = db.update_bg_job(
                bg_id,
                status="cancelled",
                progress_message="Đã hủy tác vụ.",
            )
            await self._broadcast(updated)
            return updated
        return existing

    async def _run_loop(self) -> None:
        while self._running:
            try:
                job = db.claim_next_queued_bg_job()
                if job is None:
                    if self._wake_event is None:
                        await asyncio.sleep(0.5)
                        continue
                    self._wake_event.clear()
                    job = db.claim_next_queued_bg_job()
                    if job is None:
                        with suppress(asyncio.TimeoutError):
                            await asyncio.wait_for(self._wake_event.wait(), timeout=5.0)
                        continue

                await self._broadcast(job)
                handler = self._handlers.get(job["job_type"])
                if handler is None:
                    failed = db.update_bg_job(
                        job["id"],
                        status="failed",
                        error_message=f"Không có handler cho job_type '{job['job_type']}'.",
                    )
                    await self._broadcast(failed)
                    continue

                job_id = job["id"]

                async def report_progress(pct: int, msg: str = "") -> None:
                    clamped = max(0, min(100, int(pct)))
                    upd = db.update_bg_job(
                        job_id,
                        progress=clamped,
                        progress_message=str(msg),
                    )
                    await self._broadcast(upd)

                cancel_ev = threading.Event()
                latest_before = db.get_bg_job(job_id)
                if latest_before and latest_before.get("status") == "cancelled":
                    cancel_ev.set()
                self._cancel_events[job_id] = cancel_ev
                self._current_job_id = job_id
                self._current_task = asyncio.create_task(handler(job, report_progress))
                try:
                    result = await self._current_task
                    latest = db.get_bg_job(job_id)
                    result_cancelled = isinstance(result, dict) and result.get("cancelled") is True
                    result_failed = isinstance(result, dict) and result.get("ok") is False
                    if result_cancelled or (latest and latest.get("status") == "cancelled"):
                        cancelled_job = db.update_bg_job(
                            job_id,
                            status="cancelled",
                            progress_message="Đã hủy tác vụ.",
                            result=result if isinstance(result, dict) else {"result": result},
                        )
                        await self._broadcast(cancelled_job)
                    elif result_failed:
                        err_msg = str(
                            result.get("error")
                            or result.get("summary")
                            or result.get("stderr")
                            or "Tác vụ nền hoàn tất thực thi nhưng kết quả nghiệp vụ không đạt (ok=false)."
                        )[:1000]
                        failed_job = db.update_bg_job(
                            job_id,
                            status="failed",
                            progress=100,
                            progress_message="Thất bại (kết quả không đạt)",
                            error_message=err_msg,
                            result=result,
                        )
                        await self._broadcast(failed_job)
                    else:
                        done_job = db.update_bg_job(
                            job_id,
                            status="completed",
                            progress=100,
                            progress_message="Hoàn tất",
                            result=result if isinstance(result, dict) else {"result": result},
                        )
                        await self._broadcast(done_job)
                except asyncio.CancelledError:
                    if not self._running:
                        interrupted = db.update_bg_job(
                            job_id,
                            status="interrupted",
                            error_message="Server đã dừng khi tác vụ nền đang chạy.",
                        )
                        await self._broadcast(interrupted)
                        break
                    cancelled = db.update_bg_job(
                        job_id,
                        status="cancelled",
                        progress_message="Đã hủy tác vụ.",
                    )
                    await self._broadcast(cancelled)
                except Exception as exc:
                    failed = db.update_bg_job(
                        job_id,
                        status="failed",
                        error_message=str(exc)[:1000],
                    )
                    await self._broadcast(failed)
                finally:
                    self._current_job_id = None
                    self._current_task = None
                    self._cancel_events.pop(job_id, None)
            except asyncio.CancelledError:
                break
            except Exception:
                logger.exception("BackgroundJobWorker loop error")
                await asyncio.sleep(1.0)


bg_worker = BackgroundJobWorker()
