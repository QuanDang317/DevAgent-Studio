import asyncio
from typing import Any, Dict, List, Set, Tuple
from fastapi import WebSocket


class ConnectionManager:
    """Thread/async-safe WebSocket connection manager with per-connection send locks and timeout cleanup."""

    def __init__(self) -> None:
        self.active_connections: Set[WebSocket] = set()
        self._conn_locks: Dict[WebSocket, asyncio.Lock] = {}
        self._lock = asyncio.Lock()

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        async with self._lock:
            self.active_connections.add(websocket)
            self._conn_locks[websocket] = asyncio.Lock()

    async def disconnect(self, websocket: WebSocket) -> None:
        async with self._lock:
            self.active_connections.discard(websocket)
            self._conn_locks.pop(websocket, None)

    async def _send_safe(self, conn: WebSocket, lock: asyncio.Lock, message: Dict[str, Any]) -> None:
        async with lock:
            await asyncio.wait_for(conn.send_json(message), timeout=3.0)

    async def send_personal(self, websocket: WebSocket, event_type: str, payload: Dict[str, Any]) -> bool:
        async with self._lock:
            lock = self._conn_locks.get(websocket)
        if lock is None:
            return False
        try:
            await self._send_safe(websocket, lock, {"type": event_type, "payload": payload})
            return True
        except Exception:
            await self.disconnect(websocket)
            return False

    async def broadcast(self, event_type: str, payload: Dict[str, Any]) -> None:
        async with self._lock:
            targets: List[Tuple[WebSocket, asyncio.Lock]] = [
                (conn, self._conn_locks.get(conn) or asyncio.Lock())
                for conn in self.active_connections
            ]
        if not targets:
            return
        message = {"type": event_type, "payload": payload}
        results = await asyncio.gather(
            *[self._send_safe(conn, lock, message) for conn, lock in targets],
            return_exceptions=True,
        )
        for (conn, _), res in zip(targets, results):
            if isinstance(res, Exception):
                await self.disconnect(conn)


ws_manager = ConnectionManager()
