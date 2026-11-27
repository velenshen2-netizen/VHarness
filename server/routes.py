import json
import logging
import shutil

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, select

from . import auth
from .config import settings
from .db import AsyncSession, Conversation, Event, SessionLocal, User, get_db
from .sessions import manager, workspace_for
from .uploads import MAX_FILES_PER_MESSAGE, inside, save_uploads

log = logging.getLogger("vharness.api")
api = APIRouter(prefix="/api")


@api.get("/health")
async def health():
    return {"ok": True, "sessions": len(manager.sessions)}


# ---------------- auth ----------------
class Credentials(BaseModel):
    username: str = Field(min_length=2, max_length=64, pattern=r"^[A-Za-z0-9_.\-]+$")
    password: str = Field(min_length=6, max_length=128)


class LoginBody(BaseModel):
    username: str = Field(max_length=64)
    password: str = Field(max_length=128)


def _user_dict(user: User) -> dict:
    return {"id": user.id, "username": user.username, "role": user.role}


def _token_resp(user: User) -> dict:
    return {"token": auth.create_token(user), "user": _user_dict(user)}


@api.post("/auth/register")
async def register(body: Credentials, db: AsyncSession = Depends(get_db)):
    if not settings.allow_register:
        raise HTTPException(403, "未開放註冊")
    return _token_resp(await auth.register(db, body.username, body.password))


@api.post("/auth/login")
async def login(body: LoginBody, db: AsyncSession = Depends(get_db)):
    user = (await db.execute(select(User).where(User.username == body.username))).scalar_one_or_none()
    if not user or not auth.verify_password(body.password, user.password_hash):
        raise HTTPException(401, "帳號或密碼錯誤")
    return _token_resp(user)


@api.get("/auth/me")
async def me(user: User = Depends(auth.current_user)):
    return _user_dict(user)


# ---------------- conversations ----------------
class NewConversation(BaseModel):
    title: str = "新對話"
    # None = a private workspace for this conversation (c<id>). A name lets several
    # conversations share one workspace (kept for API clients; the UI doesn't use it).
    project: str | None = Field(None, max_length=64)


def _private_project(conv: Conversation) -> bool:
    return conv.project == f"c{conv.id}"


class PatchConversation(BaseModel):
    title: str = Field(min_length=1, max_length=200)


def _conv_dict(c: Conversation) -> dict:
    return {"id": c.id, "title": c.title, "project": c.project,
            "created_at": c.created_at.isoformat(), "updated_at": c.updated_at.isoformat()}


async def _own_conv(conv_id: int, user: User, db: AsyncSession) -> Conversation:
    conv = await db.get(Conversation, conv_id)
    if not conv or conv.user_id != user.id:
        raise HTTPException(404, "找不到對話")
    return conv


@api.get("/conversations")
async def list_conversations(user: User = Depends(auth.current_user), db: AsyncSession = Depends(get_db)):
    # Conversations without any message (e.g. a draft that only got an upload) are not listed.
    has_events = select(Event.id).where(Event.conversation_id == Conversation.id).exists()
    rows = await db.execute(select(Conversation).where(Conversation.user_id == user.id, has_events)
                            .order_by(Conversation.updated_at.desc()))
    return [_conv_dict(c) for c in rows.scalars()]


@api.post("/conversations")
async def create_conversation(body: NewConversation, user: User = Depends(auth.current_user),
                              db: AsyncSession = Depends(get_db)):
    conv = Conversation(user_id=user.id, title=body.title, project=body.project or "_pending")
    db.add(conv)
    await db.flush()
    if not body.project:
        conv.project = f"c{conv.id}"
    await db.commit()
    workspace_for(user.id, conv.project)
    return _conv_dict(conv)


@api.patch("/conversations/{conv_id}")
async def rename_conversation(conv_id: int, body: PatchConversation, user: User = Depends(auth.current_user),
                              db: AsyncSession = Depends(get_db)):
    conv = await _own_conv(conv_id, user, db)
    conv.title = body.title
    await db.commit()
    return _conv_dict(conv)


@api.delete("/conversations/{conv_id}")
async def delete_conversation(conv_id: int, user: User = Depends(auth.current_user),
                              db: AsyncSession = Depends(get_db)):
    conv = await _own_conv(conv_id, user, db)
    await manager.drop(conv.id)
    private = _private_project(conv)
    await db.execute(delete(Event).where(Event.conversation_id == conv.id))
    await db.delete(conv)
    await db.commit()
    if private:  # the workspace belonged to this conversation only
        shutil.rmtree(workspace_for(user.id, f"c{conv_id}"), ignore_errors=True)
    return {"ok": True}


@api.get("/conversations/{conv_id}/events")
async def conversation_events(conv_id: int, user: User = Depends(auth.current_user),
                              db: AsyncSession = Depends(get_db)):
    await _own_conv(conv_id, user, db)
    rows = await db.execute(select(Event).where(Event.conversation_id == conv_id).order_by(Event.id))
    return [e.data for e in rows.scalars()]


# ---------------- workspace files ----------------
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv"}


@api.get("/conversations/{conv_id}/files")
async def list_files(conv_id: int, user: User = Depends(auth.current_user), db: AsyncSession = Depends(get_db)):
    conv = await _own_conv(conv_id, user, db)
    root = workspace_for(user.id, conv.project)
    out = []
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        out.append({"path": rel.as_posix(), "dir": p.is_dir(), "size": p.stat().st_size if p.is_file() else 0})
        if len(out) >= 2000:
            break
    return {"files": out}


@api.post("/conversations/{conv_id}/upload")
async def upload_files(conv_id: int, files: list[UploadFile] = File(...), user: User = Depends(auth.current_user),
                       db: AsyncSession = Depends(get_db)):
    conv = await _own_conv(conv_id, user, db)
    return await save_uploads(workspace_for(user.id, conv.project), files)


@api.get("/conversations/{conv_id}/raw")
async def raw_file(conv_id: int, path: str = Query(...), token: str = Query(""),
                   db: AsyncSession = Depends(get_db)):
    """Serve a workspace file as-is (file viewer, image thumbnails, downloads).
    Token via query because <img>/<a> can't send an Authorization header."""
    user = await auth.user_from_token(token, db)
    conv = await _own_conv(conv_id, user, db)
    root = workspace_for(user.id, conv.project)
    if not inside(root, path):
        raise HTTPException(403, "路徑不合法")
    p = (root / path).resolve()
    if not p.is_file():
        raise HTTPException(404, "檔案不存在")
    return FileResponse(p, filename=p.name, content_disposition_type="inline")


# ---------------- websocket ----------------
@api.websocket("/ws/{conv_id}")
async def ws_conversation(ws: WebSocket, conv_id: int, token: str = Query("")):
    await ws.accept()
    try:
        async with SessionLocal() as db:
            user = await auth.user_from_token(token, db)
            conv = await _own_conv(conv_id, user, db)
    except HTTPException as e:
        await ws.send_json({"type": "error", "message": e.detail, "fatal": True})
        await ws.close(code=4401)
        return

    async def send(event: dict):
        await ws.send_text(json.dumps(event, ensure_ascii=False, default=str))

    session = None
    try:
        while True:
            msg = await ws.receive_json()
            kind = msg.get("type")
            if session is None or not session.alive:
                try:
                    session = await manager.get(conv, user)
                except HTTPException as e:
                    await send({"type": "error", "message": e.detail})
                    continue
                except RuntimeError as e:
                    await send({"type": "error", "message": str(e)})
                    continue
                await session.attach(send)

            if kind == "hello":
                pass
            elif kind == "user_message" and (
                    (text := (msg.get("text") or "").strip()) or msg.get("attachments")):
                attachments = [a for a in (msg.get("attachments") or []) if isinstance(a, dict)]
                attachments = attachments[:MAX_FILES_PER_MESSAGE]
                if conv.title == "新對話":
                    conv.title = (text or "、".join(a.get("name", "") for a in attachments))[:40] or "新對話"
                    async with SessionLocal() as db:
                        c = await db.get(Conversation, conv.id)
                        c.title = conv.title
                        await db.commit()
                    await send({"type": "title", "title": conv.title})
                await session.submit(text, attachments)
            elif kind == "interrupt":
                await session.interrupt()
            elif kind == "permission_response":
                session.resolve_permission(msg.get("request_id", ""), bool(msg.get("allow")),
                                           bool(msg.get("always")), msg.get("message", ""))
            elif kind == "set_auto_edit":
                session.set_auto_edit(bool(msg.get("on")))
                await send({"type": "status", "busy": session.busy, "auto_edit": bool(msg.get("on"))})
    except WebSocketDisconnect:
        pass
    except Exception:  # noqa: BLE001
        log.exception("ws error")
    finally:
        if session:
            session.detach(send)
