"""SessionManager: maps conversation -> live AgentSession, enforces per-user limits, reaps idle ones.

Single-process, in-memory. For multi-worker deployment, route each conversation to a fixed
worker (sticky sessions) or move sessions into per-user sandbox containers.
"""
import asyncio
import logging
import re
import time
from pathlib import Path

from fastapi import HTTPException

from .config import settings
from .db import Conversation, User
from .agent import AgentSession

log = logging.getLogger("vharness.sessions")

_SAFE = re.compile(r"[^A-Za-z0-9_\-]")


def workspace_for(user_id: int, project: str) -> Path:
    name = _SAFE.sub("_", project)[:64] or "default"
    p = settings.workspaces_dir / f"u{user_id}" / name
    p.mkdir(parents=True, exist_ok=True)
    return p


class SessionManager:
    def __init__(self):
        self.sessions: dict[int, AgentSession] = {}
        self._lock = asyncio.Lock()
        self._reaper: asyncio.Task | None = None

    async def get(self, conv: Conversation, user: User) -> AgentSession:
        async with self._lock:
            s = self.sessions.get(conv.id)
            if s and s.alive:
                return s
            self.sessions.pop(conv.id, None)

            mine = [x for x in self.sessions.values() if x.user_id == user.id]
            if len(mine) >= settings.max_sessions_per_user:
                idle = sorted((x for x in mine if not x.busy), key=lambda x: x.last_active)
                if not idle:
                    raise HTTPException(429, f"同時執行的對話已達上限 ({settings.max_sessions_per_user})")
                await self._close(idle[0])

            s = AgentSession(conv, user.username, user.role, workspace_for(user.id, conv.project))
            await s.start()
            self.sessions[conv.id] = s
            log.info("started session conv=%s user=%s", conv.id, user.username)
            return s

    async def drop(self, conv_id: int) -> None:
        async with self._lock:
            s = self.sessions.get(conv_id)
            if s:
                await self._close(s)

    async def _close(self, s: AgentSession) -> None:
        self.sessions.pop(s.conv_id, None)
        await s.close()
        log.info("closed session conv=%s", s.conv_id)

    async def _reap_loop(self) -> None:
        while True:
            await asyncio.sleep(60)
            cutoff = time.monotonic() - settings.session_idle_minutes * 60
            async with self._lock:
                for s in list(self.sessions.values()):
                    if not s.busy and not s.subscribers and s.last_active < cutoff:
                        await self._close(s)

    def start(self) -> None:
        self._reaper = asyncio.create_task(self._reap_loop())

    async def shutdown(self) -> None:
        if self._reaper:
            self._reaper.cancel()
        for s in list(self.sessions.values()):
            await self._close(s)


manager = SessionManager()
