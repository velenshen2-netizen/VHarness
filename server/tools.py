"""Custom in-process MCP tools (whoami, current_time, send_email).

This is the extension point for enterprise integrations (internal APIs, DBs, ticketing...).
Tools are built per session so they can carry the calling user's identity / credentials.
Tool names exposed to the model: mcp__vh__<name>.
"""
import asyncio
import mimetypes
import smtplib
import ssl
from datetime import datetime
from email.message import EmailMessage
from email.utils import formataddr, getaddresses
from pathlib import Path
from typing import Any

from claude_agent_sdk import create_sdk_mcp_server, tool

from .config import settings
from .uploads import inside

SERVER_NAME = "vh"

# Tools with outward-facing, irreversible effects. They are never auto-allowed:
# every call goes through the user's permission prompt, and "always allow" is refused.
CONFIRM_EVERY_TIME = {f"mcp__{SERVER_NAME}__send_email"}


def _text(s: str, error: bool = False) -> dict[str, Any]:
    r: dict[str, Any] = {"content": [{"type": "text", "text": s}]}
    if error:
        r["is_error"] = True
    return r


def build_tools_server(username: str, role: str, workspace: Path):
    @tool("whoami", "取得目前登入使用者的帳號與角色", {})
    async def whoami(args: dict[str, Any]) -> dict[str, Any]:
        return _text(f"username={username}, role={role}")

    @tool("current_time", "取得伺服器目前的日期時間", {})
    async def current_time(args: dict[str, Any]) -> dict[str, Any]:
        return _text(datetime.now().isoformat(timespec="seconds"))

    # Example for later:
    # @tool("query_erp_order", "依訂單號查詢 ERP 訂單", {"order_id": str})
    # async def query_erp_order(args): ... call internal API with this user's token ...

    @tool("send_email",
          "發送電子郵件。每次發送前系統都會請使用者確認收件人與內容。"
          "撰寫完整、得體的內文；附件只能是工作目錄內的檔案。", SEND_EMAIL_SCHEMA)
    async def send_email(args: dict[str, Any]) -> dict[str, Any]:
        try:
            msg, rcpts = build_message(
                username=username, workspace=workspace, to=args.get("to") or [], cc=args.get("cc"),
                subject=args.get("subject", ""), body=args.get("body", ""), attachments=args.get("attachments"))
            await asyncio.to_thread(smtp_send, msg, rcpts)
        except MailError as e:
            return _text(str(e), error=True)
        return _text(f"已發送給 {', '.join(rcpts)}，主旨：{args.get('subject', '')}")

    tools = [whoami, current_time, send_email]
    server = create_sdk_mcp_server(name=SERVER_NAME, version="0.1.0", tools=tools)
    # names that are safe to auto-allow (no confirmation prompt)
    names = [n for n in (f"mcp__{SERVER_NAME}__{t.name}" for t in tools) if n not in CONFIRM_EVERY_TIME]
    return server, names


# ---------------------------------------------------------------------------
# send_email: SMTP
# ---------------------------------------------------------------------------
SEND_EMAIL_SCHEMA = {
    "type": "object",
    "properties": {
        "to": {"type": "array", "items": {"type": "string"}, "description": "收件人 email 地址"},
        "cc": {"type": "array", "items": {"type": "string"}, "description": "副本收件人（可省略）"},
        "subject": {"type": "string", "description": "郵件主旨"},
        "body": {"type": "string", "description": "郵件內文（純文字）"},
        "attachments": {"type": "array", "items": {"type": "string"},
                        "description": "附件：工作目錄內的相對路徑（可省略）"},
    },
    "required": ["to", "subject", "body"],
}
MAX_RECIPIENTS = 20
MAX_ATTACH_BYTES = 10 * 1024 * 1024


class MailError(Exception):
    pass


def _addresses(values: list[str] | None) -> list[str]:
    return [addr.strip() for _, addr in getaddresses(values or []) if "@" in addr]


def _check_domains(addrs: list[str]) -> None:
    allowed = [d.strip().lower().lstrip("@") for d in settings.smtp_allowed_domains.split(",") if d.strip()]
    if not allowed:
        return
    bad = [a for a in addrs if a.rsplit("@", 1)[1].lower() not in allowed]
    if bad:
        raise MailError(f"收件人網域不在允許清單（{', '.join(allowed)}）：{', '.join(bad)}")


def build_message(*, username: str, workspace: Path, to: list[str], subject: str, body: str,
                  cc: list[str] | None = None, attachments: list[str] | None = None) -> tuple[EmailMessage, list[str]]:
    if not settings.smtp_host:
        raise MailError("郵件功能尚未設定：請管理員在 .env 設定 VH_SMTP_HOST / VH_SMTP_FROM")
    to_a, cc_a = _addresses(to), _addresses(cc)
    rcpts = to_a + cc_a
    if not to_a:
        raise MailError("沒有有效的收件人地址")
    if len(rcpts) > MAX_RECIPIENTS:
        raise MailError(f"收件人過多（上限 {MAX_RECIPIENTS}）")
    _check_domains(rcpts)

    msg = EmailMessage()
    msg["From"] = formataddr((settings.smtp_from_name, settings.smtp_from))
    msg["To"] = ", ".join(to_a)
    if cc_a:
        msg["Cc"] = ", ".join(cc_a)
    msg["Subject"] = subject
    msg["X-VHarness-User"] = username
    msg.set_content(body + f"\n\n--\n此郵件由 VHarness 使用者「{username}」透過 AI 助理發送。")

    total = 0
    for rel in attachments or []:
        if not inside(workspace, rel):
            raise MailError(f"附件路徑不在工作目錄內：{rel}")
        p = (workspace / rel).resolve()
        if not p.is_file():
            raise MailError(f"附件不存在：{rel}")
        total += p.stat().st_size
        if total > MAX_ATTACH_BYTES:
            raise MailError("附件總大小超過 10MB")
        ctype, _ = mimetypes.guess_type(p.name)
        maintype, subtype = (ctype or "application/octet-stream").split("/", 1)
        data = p.read_bytes()
        if maintype == "text":
            try:  # declare charset so non-ASCII text attachments aren't garbled
                msg.add_attachment(data.decode("utf-8"), subtype=subtype, filename=p.name)
                continue
            except UnicodeDecodeError:
                maintype, subtype = "application", "octet-stream"
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=p.name)
    return msg, rcpts


def smtp_send(msg: EmailMessage, rcpts: list[str]) -> None:
    s = settings
    try:
        if s.smtp_security == "ssl":
            conn = smtplib.SMTP_SSL(s.smtp_host, s.smtp_port, timeout=30, context=ssl.create_default_context())
        else:
            conn = smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=30)
        with conn:
            if s.smtp_security == "starttls":
                conn.starttls(context=ssl.create_default_context())
            if s.smtp_username:
                conn.login(s.smtp_username, s.smtp_password)
            conn.send_message(msg, to_addrs=rcpts)
    except (smtplib.SMTPException, OSError) as e:
        raise MailError(f"SMTP 發送失敗：{e}") from e
