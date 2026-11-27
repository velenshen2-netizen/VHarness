"""Workspace files: the path check shared by everything, plus uploads.

Uploads are saved into the conversation workspace (uploads/); text is extracted from
office/PDF documents, and attachments are turned into content blocks for the model:
- Images are sent to the model inline as image blocks (Gemma 4 is multimodal).
- Documents are referenced by path; their extracted text is inlined when short enough,
  otherwise the agent reads the extracted .txt with the Read tool.
"""
import base64
import re
from pathlib import Path

from fastapi import HTTPException, UploadFile


def inside(root: Path, value: str) -> bool:
    """True if `value` (absolute, or relative to root) resolves to a path inside `root`."""
    p = Path(value)
    if not p.is_absolute():
        p = root / p
    try:
        return p.resolve().is_relative_to(root.resolve())
    except OSError:
        return False


UPLOAD_DIR = "uploads"
MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_FILES_PER_MESSAGE = 10
INLINE_TEXT_CHARS = 30_000

IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
               ".gif": "image/gif", ".webp": "image/webp"}
TEXT_EXTS = {".txt", ".md", ".csv", ".tsv", ".json", ".xml", ".yaml", ".yml", ".log", ".ini", ".toml",
             ".py", ".js", ".ts", ".tsx", ".jsx", ".java", ".c", ".cpp", ".h", ".cs", ".go", ".rs",
             ".sql", ".sh", ".ps1", ".html", ".css"}
EXTRACT_EXTS = {".pdf", ".docx", ".xlsx", ".pptx"}

_UNSAFE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def _safe_name(name: str) -> str:
    name = _UNSAFE.sub("_", Path(name or "file").name).strip(". ") or "file"
    return name[:120]


def _unique(dir_: Path, name: str) -> Path:
    p = dir_ / name
    stem, suf, i = p.stem, p.suffix, 1
    while p.exists():
        p = dir_ / f"{stem}({i}){suf}"
        i += 1
    return p


def extract_text(path: Path) -> str | None:
    ext = path.suffix.lower()
    try:
        if ext == ".pdf":
            from pypdf import PdfReader
            pages = PdfReader(str(path)).pages
            return "\n\n".join(f"--- 第 {i + 1} 頁 ---\n{p.extract_text() or ''}" for i, p in enumerate(pages))
        if ext == ".docx":
            import docx
            d = docx.Document(str(path))
            parts = [p.text for p in d.paragraphs]
            for t in d.tables:
                parts += [" | ".join(c.text for c in row.cells) for row in t.rows]
            return "\n".join(parts)
        if ext == ".xlsx":
            from openpyxl import load_workbook
            wb = load_workbook(str(path), read_only=True, data_only=True)
            out = []
            for ws in wb.worksheets:
                out.append(f"--- 工作表：{ws.title} ---")
                for row in ws.iter_rows(values_only=True):
                    if any(v is not None for v in row):
                        out.append(",".join("" if v is None else str(v) for v in row))
            return "\n".join(out)
        if ext == ".pptx":
            from pptx import Presentation
            prs = Presentation(str(path))
            out = []
            for i, slide in enumerate(prs.slides, 1):
                out.append(f"--- 第 {i} 張投影片 ---")
                out += [s.text_frame.text for s in slide.shapes if s.has_text_frame]
            return "\n".join(out)
    except ImportError:
        return None
    except Exception as e:  # noqa: BLE001 - corrupt/encrypted files
        return f"[無法抽取文字：{e}]"
    return None


async def save_uploads(workspace: Path, files: list[UploadFile]) -> list[dict]:
    if len(files) > MAX_FILES_PER_MESSAGE:
        raise HTTPException(400, f"一次最多上傳 {MAX_FILES_PER_MESSAGE} 個檔案")
    dest = workspace / UPLOAD_DIR
    dest.mkdir(parents=True, exist_ok=True)
    out = []
    for f in files:
        data = await f.read(MAX_FILE_BYTES + 1)
        if len(data) > MAX_FILE_BYTES:
            raise HTTPException(413, f"{f.filename} 超過 20MB")
        p = _unique(dest, _safe_name(f.filename or "file"))
        p.write_bytes(data)
        item = {"path": p.relative_to(workspace).as_posix(), "name": p.name, "size": len(data),
                "kind": "image" if p.suffix.lower() in IMAGE_TYPES else "document"}
        if p.suffix.lower() in EXTRACT_EXTS:
            text = extract_text(p)
            if text is not None:
                tp = p.with_name(p.name + ".txt")
                tp.write_text(text, encoding="utf-8")
                item["text_path"] = tp.relative_to(workspace).as_posix()
        out.append(item)
    return out


def build_content(workspace: Path, text: str, attachments: list[dict]) -> list[dict]:
    """Anthropic content blocks for one user turn."""
    blocks: list[dict] = []
    notes: list[str] = []
    for a in attachments[:MAX_FILES_PER_MESSAGE]:
        rel = a.get("path", "")
        if not rel or not inside(workspace, rel):
            continue
        p = (workspace / rel).resolve()
        if not p.is_file():
            continue
        ext = p.suffix.lower()
        if ext in IMAGE_TYPES and p.stat().st_size <= MAX_IMAGE_BYTES:
            blocks.append({"type": "image", "source": {"type": "base64", "media_type": IMAGE_TYPES[ext],
                                                       "data": base64.b64encode(p.read_bytes()).decode()}})
            notes.append(f"- 圖片 {rel}（已附在訊息中）")
            continue
        src = (workspace / a["text_path"]) if a.get("text_path") and inside(workspace, a["text_path"]) else \
            (p if ext in TEXT_EXTS else None)
        if src and src.is_file():
            content = src.read_text(encoding="utf-8", errors="replace")
            label = f"{rel}" + (f"（文字版：{a['text_path']}）" if a.get("text_path") else "")
            if len(content) <= INLINE_TEXT_CHARS:
                blocks.append({"type": "text", "text": f"<file path=\"{rel}\">\n{content}\n</file>"})
                notes.append(f"- 文件 {label}（內容已附在訊息中）")
            else:
                notes.append(f"- 文件 {label}，內容較長（{len(content)} 字），請用 Read 工具分段讀取文字版")
        else:
            notes.append(f"- 檔案 {rel}（二進位檔，必要時用 Bash 搭配 Python 處理）")
    header = "使用者上傳了以下檔案（位於工作目錄內）：\n" + "\n".join(notes) if notes else ""
    blocks.append({"type": "text", "text": (header + "\n\n" if header else "") + (text or "請查看我上傳的檔案。")})
    return blocks
