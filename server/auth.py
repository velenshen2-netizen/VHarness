import logging
from datetime import timedelta

import bcrypt
import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select

from .config import settings
from .db import AsyncSession, SessionLocal, User, get_db, utcnow

_bearer = HTTPBearer(auto_error=False)
log = logging.getLogger("vharness.auth")


def hash_password(pw: str) -> str:
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt()).decode()


def verify_password(pw: str, hashed: str) -> bool:
    return bcrypt.checkpw(pw.encode(), hashed.encode())


def create_token(user: User) -> str:
    payload = {"sub": str(user.id), "name": user.username, "role": user.role,
               "exp": utcnow() + timedelta(hours=settings.jwt_expire_hours)}
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")


async def user_from_token(token: str | None, db: AsyncSession) -> User:
    if not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "未登入")
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
    except jwt.PyJWTError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "登入已失效")
    user = await db.get(User, int(payload["sub"]))
    if not user:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "使用者不存在")
    return user


async def current_user(cred: HTTPAuthorizationCredentials | None = Depends(_bearer),
                       db: AsyncSession = Depends(get_db)) -> User:
    return await user_from_token(cred.credentials if cred else None, db)


async def register(db: AsyncSession, username: str, password: str) -> User:
    if (await db.execute(select(User).where(User.username == username))).scalar_one_or_none():
        raise HTTPException(400, "賬號已存在")
    user = User(username=username, password_hash=hash_password(password), role="user")
    db.add(user)
    await db.commit()
    return user


async def ensure_initial_admin() -> None:
    """Create the built-in admin account (default admin/admin) if the system has no admin yet."""
    async with SessionLocal() as db:
        if (await db.execute(select(User.id).where(User.role == "admin").limit(1))).first():
            return
        db.add(User(username=settings.admin_username, password_hash=hash_password(settings.admin_password),
                    role="admin"))
        await db.commit()
        log.info("已建立初始管理員帳號：%s", settings.admin_username)
