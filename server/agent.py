"""AgentSession: one long-lived ClaudeSDKClient (CLI subprocess) per conversation.

Also holds the workspace path guard (PreToolUse hook) that keeps file tools inside the
user's workspace.

The whole client lifecycle runs inside a single asyncio task (`_runner`) because the SDK's
anyio task groups must be entered and exited from the same task. Other code talks to it via
a prompt queue, `interrupt()`, and `resolve_permission()`.
"""
import asyncio
import json
import logging
import platform
import time
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    HookMatcher,
    PermissionResultAllow,
    PermissionResultDeny,
    ResultMessage,
    StreamEvent,
    SystemMessage,
    TextBlock,
    ThinkingBlock,
    ToolPermissionContext,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
)

from .config import settings
from .db import AuditLog, Conversation, Event, SessionLocal, utcnow
from .tools import CONFIRM_EVERY_TIME, build_tools_server
from .uploads import build_content, inside

log = logging.getLogger("vharness.agent")

BUILTIN_TOOLS = ["Read", "Write", "Edit", "Glob", "Grep", "Bash"]
READONLY_TOOLS = ["Read", "Glob", "Grep"]
EDIT_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
EPHEMERAL = {"text_delta", "status", "permission_request", "permission_resolved", "error"}

Sender = Callable[[dict], Awaitable[None]]

# tool name -> the input field holding the path it touches
PATH_KEYS = {"Read": "file_path", "Write": "file_path", "Edit": "file_path", "MultiEdit": "file_path",
             "NotebookEdit": "notebook_path", "Glob": "path", "Grep": "path"}


def make_path_guard(root: Path, on_block):
    """PreToolUse hook: deny file tools whose path resolves outside `root`."""
    async def guard(input_data: dict[str, Any], tool_use_id: str | None, context) -> dict[str, Any]:
        key = PATH_KEYS.get(input_data.get("tool_name", ""))
        value = (input_data.get("tool_input") or {}).get(key) if key else None
        if value and not inside(root, value):
            await on_block(input_data["tool_name"], value)
            return {"hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": f"路徑 {value} 不在你的工作目錄內，只能存取 {root}",
            }}
        return {}

    return guard


def _system_prompt(username: str, cwd: Path) -> str:
    return (
        "你是 VHarness，一個在瀏覽器中運行的程式開發助理（coding agent）。\n"
        f"- 使用者：{username}\n"
        f"- 工作目錄：{cwd}（只能讀寫這個目錄內的檔案，請使用相對路徑）\n"
        f"- 作業系統：{platform.system()}；Bash 工具在 Windows 上是 Git Bash\n"
        "- 回答使用繁體中文，簡潔、直接。修改程式前先讀檔；做完後簡要說明改了什麼。\n"
        "- 需要時主動使用工具，不要要求使用者自己執行指令。\n"
        "- 任務符合某個 skill 的描述時，先用 Skill 工具載入該 skill，再照它的步驟做。"
    )


def discover_plugins() -> tuple[list[dict], list[str]]:
    """Platform plugins under plugins/<name>/ (standard Claude Code plugin layout).

    Returns the SDK `plugins` list and the fully-qualified skill names (`<plugin>:<skill>`)
    to enable. Only these skills are exposed — Claude Code's built-in plugin skills stay hidden.
    Re-scanned for every new session, so a newly added skill shows up in the next conversation.
    """
    plugins, skills = [], []
    if not settings.plugins_dir.is_dir():
        return plugins, skills
    for d in sorted(settings.plugins_dir.iterdir()):
        manifest = d / ".claude-plugin" / "plugin.json"
        if not manifest.is_file():
            continue
        try:
            name = json.loads(manifest.read_text(encoding="utf-8"))["name"]
        except (ValueError, KeyError) as e:
            log.warning("skip plugin %s: bad plugin.json (%s)", d.name, e)
            continue
        plugins.append({"type": "local", "path": str(d)})
        if (d / "skills").is_dir():
            skills += [f"{name}:{s.name}" for s in sorted((d / "skills").iterdir()) if (s / "SKILL.md").is_file()]
    return plugins, skills


def _tool_result_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    parts = []
    for c in content:
        if isinstance(c, dict):
            parts.append(c.get("text") or f"[{c.get('type', 'data')}]")
        else:
            parts.append(str(c))
    return "\n".join(parts)


class AgentSession:
    def __init__(self, conv: Conversation, username: str, role: str, cwd: Path):
        self.conv_id = conv.id
        self.user_id = conv.user_id
        self.username = username
        self.role = role
        self.cwd = cwd
        self.resume_id = conv.sdk_session_id
        self.subscribers: set[Sender] = set()
        self.busy = False
        self.last_active = time.monotonic()
        self.auto_allow: set[str] = set()  # tools approved "always" for this session
        self.pending: dict[str, tuple[asyncio.Future, dict]] = {}
        self._prompts: asyncio.Queue[str | list[dict] | None] = asyncio.Queue()
        self._client: ClaudeSDKClient | None = None
        self._ready = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._start_error: str | None = None

    # ---------- lifecycle ----------
    @property
    def alive(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
        self._task = asyncio.create_task(self._runner(), name=f"agent-{self.conv_id}")
        await self._ready.wait()
        if self._start_error:
            raise RuntimeError(self._start_error)

    async def close(self) -> None:
        for fut, _ in self.pending.values():
            if not fut.done():
                fut.set_result(PermissionResultDeny(message="工作階段已關閉", interrupt=True))
        await self._prompts.put(None)
        if self._task:
            try:
                await asyncio.wait_for(self._task, timeout=15)
            except Exception:  # includes TimeoutError
                self._task.cancel()

    def _options(self) -> ClaudeAgentOptions:
        mcp_server, mcp_names = build_tools_server(self.username, self.role, self.cwd)
        plugins, skills = discover_plugins()
        claude_home = settings.data_dir / "claude_home" / f"u{self.user_id}"
        claude_home.mkdir(parents=True, exist_ok=True)

        async def on_block(tool: str, path: str):
            await self._audit("path_block", f"{tool} {path}")

        return ClaudeAgentOptions(
            cwd=str(self.cwd),
            model=settings.llm_model,
            system_prompt=_system_prompt(self.username, self.cwd),
            tools=BUILTIN_TOOLS + (["Skill"] if skills else []),
            allowed_tools=READONLY_TOOLS + mcp_names,
            permission_mode="default",
            can_use_tool=self._can_use_tool,
            hooks={"PreToolUse": [HookMatcher(matcher="Read|Write|Edit|MultiEdit|NotebookEdit|Glob|Grep",
                                              hooks=[make_path_guard(self.cwd, on_block)])]},
            mcp_servers={"vh": mcp_server},
            plugins=plugins,
            skills=skills,  # explicit list ([] when none) also hides Claude Code's built-in skills
            # Must stay [] (not None): with skills set, None would make the SDK read user/project
            # settings — including a .claude/settings.json the agent could write into its workspace.
            setting_sources=[],
            max_turns=settings.max_turns,
            include_partial_messages=True,
            resume=self.resume_id,
            env={
                "ANTHROPIC_BASE_URL": settings.llm_base_url,
                "ANTHROPIC_API_KEY": settings.llm_api_key,
                "ANTHROPIC_MODEL": settings.llm_model,
                "ANTHROPIC_DEFAULT_OPUS_MODEL": settings.llm_model,
                "ANTHROPIC_DEFAULT_SONNET_MODEL": settings.llm_model,
                "ANTHROPIC_DEFAULT_HAIKU_MODEL": settings.llm_small_model,
                "ANTHROPIC_SMALL_FAST_MODEL": settings.llm_small_model,
                "CLAUDE_CONFIG_DIR": str(claude_home),  # per-user transcripts / state
                "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
                "DISABLE_TELEMETRY": "1",
                "DISABLE_AUTOUPDATER": "1",
            },
            stderr=lambda line: log.debug("[cli %s] %s", self.conv_id, line.rstrip()),
        )

    async def _runner(self) -> None:
        try:
            async with ClaudeSDKClient(options=self._options()) as client:
                self._client = client
                self._ready.set()
                while (prompt := await self._prompts.get()) is not None:
                    await self._turn(client, prompt)
        except Exception as e:  # noqa: BLE001
            log.exception("agent session %s crashed", self.conv_id)
            if not self._ready.is_set():
                self._start_error = f"無法啟動 agent：{e}"
                self._ready.set()
            else:
                await self.emit({"type": "error", "message": f"agent 異常結束：{e}"})
        finally:
            self._client = None
            self.busy = False

    # ---------- turn ----------
    async def submit(self, text: str, attachments: list[dict] | None = None) -> None:
        if self.busy:
            await self.emit({"type": "error", "message": "上一個請求還在處理中"})
            return
        self.busy = True  # set before queueing so double-submits are rejected
        attachments = attachments or []
        meta = [{k: a.get(k) for k in ("path", "name", "kind", "size")} for a in attachments]
        await self.emit({"type": "user", "text": text, "attachments": meta})
        prompt: str | list[dict] = build_content(self.cwd, text, attachments) if attachments else text
        await self._prompts.put(prompt)

    async def _turn(self, client: ClaudeSDKClient, prompt: str | list[dict]) -> None:
        self.last_active = time.monotonic()  # busy was already set by submit()
        await self.emit({"type": "status", "busy": True})
        try:
            if isinstance(prompt, str):
                await client.query(prompt)
            else:
                async def one_message():
                    yield {"type": "user", "message": {"role": "user", "content": prompt},
                           "parent_tool_use_id": None}
                await client.query(one_message())
            async for msg in client.receive_response():
                self.last_active = time.monotonic()
                await self._handle(msg)
        except Exception as e:  # noqa: BLE001
            log.exception("turn failed")
            await self.emit({"type": "error", "message": str(e)})
        finally:
            self.busy = False
            self.last_active = time.monotonic()
            await self.emit({"type": "status", "busy": False})

    async def _handle(self, msg: Any) -> None:
        if isinstance(msg, StreamEvent):
            ev = msg.event
            if ev.get("type") == "content_block_delta" and ev.get("delta", {}).get("type") == "text_delta":
                await self.emit({"type": "text_delta", "text": ev["delta"]["text"]})
        elif isinstance(msg, AssistantMessage):
            for b in msg.content:
                if isinstance(b, TextBlock) and b.text.strip():
                    await self.emit({"type": "assistant", "text": b.text})
                elif isinstance(b, ThinkingBlock) and (b.thinking or "").strip():
                    await self.emit({"type": "thinking", "text": b.thinking})
                elif isinstance(b, ToolUseBlock):
                    await self.emit({"type": "tool_use", "id": b.id, "name": b.name, "input": b.input})
        elif isinstance(msg, UserMessage) and isinstance(msg.content, list):
            for b in msg.content:
                if isinstance(b, ToolResultBlock):
                    text = _tool_result_text(b.content)
                    await self.emit({"type": "tool_result", "tool_use_id": b.tool_use_id,
                                     "content": text[:20000], "is_error": bool(b.is_error)})
        elif isinstance(msg, SystemMessage) and msg.subtype == "init":
            sid = msg.data.get("session_id")
            if sid:
                await self._save_session_id(sid)
        elif isinstance(msg, ResultMessage):
            await self._save_session_id(msg.session_id)
            u = msg.usage or {}
            await self.emit({"type": "result", "subtype": msg.subtype, "is_error": msg.is_error,
                             "num_turns": msg.num_turns, "duration_ms": msg.duration_ms,
                             "input_tokens": u.get("input_tokens"), "output_tokens": u.get("output_tokens")})

    async def interrupt(self) -> None:
        for fut, _ in list(self.pending.values()):
            if not fut.done():
                fut.set_result(PermissionResultDeny(message="使用者中斷", interrupt=True))
        if self._client and self.busy:
            await self._client.interrupt()

    # ---------- permissions ----------
    async def _can_use_tool(self, tool: str, tool_input: dict, ctx: ToolPermissionContext):
        if tool in self.auto_allow:
            return PermissionResultAllow()
        req_id = uuid.uuid4().hex[:12]
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        req = {"type": "permission_request", "request_id": req_id, "tool": tool, "input": tool_input}
        self.pending[req_id] = (fut, req)
        await self.emit(req)
        try:
            result = await asyncio.wait_for(fut, timeout=settings.permission_timeout_seconds)
        except asyncio.TimeoutError:
            result = PermissionResultDeny(message="權限確認逾時")
        finally:
            self.pending.pop(req_id, None)
        allowed = isinstance(result, PermissionResultAllow)
        await self.emit({"type": "permission_resolved", "request_id": req_id, "allow": allowed})
        await self._audit("tool_allow" if allowed else "tool_deny", f"{tool} {str(tool_input)[:500]}")
        return result

    def resolve_permission(self, req_id: str, allow: bool, always: bool = False, message: str = "") -> None:
        item = self.pending.get(req_id)
        if not item or item[0].done():
            return
        fut, req = item
        if allow:
            if always and req["tool"] not in CONFIRM_EVERY_TIME:
                self.auto_allow.add(req["tool"])
            fut.set_result(PermissionResultAllow())
        else:
            fut.set_result(PermissionResultDeny(message=message or "使用者拒絕了這個操作"))

    def set_auto_edit(self, on: bool) -> None:
        self.auto_allow = (self.auto_allow | EDIT_TOOLS) if on else (self.auto_allow - EDIT_TOOLS)

    # ---------- fan-out & persistence ----------
    async def attach(self, send: Sender) -> None:
        self.subscribers.add(send)
        self.last_active = time.monotonic()
        await send({"type": "status", "busy": self.busy,
                    "auto_edit": EDIT_TOOLS <= self.auto_allow})
        for _, req in list(self.pending.values()):  # re-show prompts after reconnect
            await send(req)

    def detach(self, send: Sender) -> None:
        self.subscribers.discard(send)
        self.last_active = time.monotonic()

    async def emit(self, event: dict) -> None:
        if event["type"] not in EPHEMERAL:
            async with SessionLocal() as db:
                db.add(Event(conversation_id=self.conv_id, type=event["type"], data=event))
                conv = await db.get(Conversation, self.conv_id)
                if conv:
                    conv.updated_at = utcnow()
                await db.commit()
        for send in list(self.subscribers):
            try:
                await send(event)
            except Exception:  # noqa: BLE001
                self.subscribers.discard(send)

    async def _save_session_id(self, sid: str) -> None:
        if sid and sid != self.resume_id:
            self.resume_id = sid
            async with SessionLocal() as db:
                conv = await db.get(Conversation, self.conv_id)
                if conv:
                    conv.sdk_session_id = sid
                    await db.commit()

    async def _audit(self, action: str, detail: str) -> None:
        async with SessionLocal() as db:
            db.add(AuditLog(user_id=self.user_id, conversation_id=self.conv_id, action=action, detail=detail))
            await db.commit()
