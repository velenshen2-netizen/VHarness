"""End-to-end smoke test against a running server (python -m server).

Usage: .venv/Scripts/python tests/e2e_smoke.py [http://127.0.0.1:8000]
Registers two throwaway users (alice_xxxx / bob_xxxx) — run it against a test data dir
(VH_DATA_DIR=...) if you don't want them in your real database.
"""
import asyncio
import json
import sys
import uuid

import httpx
import websockets

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
WS = BASE.replace("http", "ws", 1)
sys.stdout.reconfigure(encoding="utf-8")


def user(c: httpx.Client, name: str) -> str:
    r = c.post("/api/auth/register", json={"username": name, "password": "secret123"})
    r.raise_for_status()
    return r.json()["token"]


async def run_turn(conv_id, token, text, decide):
    """Send one message; `decide(tool, input)` -> True/False for permission prompts."""
    seen = []
    async with websockets.connect(f"{WS}/api/ws/{conv_id}?token={token}", max_size=None) as ws:
        await ws.send(json.dumps({"type": "hello"}))
        await ws.send(json.dumps({"type": "user_message", "text": text}))
        while True:
            ev = json.loads(await asyncio.wait_for(ws.recv(), timeout=300))
            if ev["type"] != "text_delta":
                seen.append(ev)
                print("  <-", ev["type"], json.dumps({k: v for k, v in ev.items() if k != "type"},
                                                       ensure_ascii=False)[:160])
            if ev["type"] == "permission_request":
                ok = decide(ev["tool"], ev["input"])
                await ws.send(json.dumps({"type": "permission_response", "request_id": ev["request_id"],
                                          "allow": ok}))
            if ev["type"] == "result":
                return seen


async def main():
    tag = uuid.uuid4().hex[:6]
    with httpx.Client(base_url=BASE, timeout=30) as c:
        ta, tb = user(c, f"alice_{tag}"), user(c, f"bob_{tag}")
        ha, hb = {"Authorization": f"Bearer {ta}"}, {"Authorization": f"Bearer {tb}"}
        conv = c.post("/api/conversations", json={"project": "demo"}, headers=ha).json()
        cid = conv["id"]

        print("1) write allowed, bash denied")
        evs = await run_turn(cid, ta, "建立 hello.py，內容印出 Hello VHarness，然後用 bash 執行 python hello.py",
                             lambda tool, i: tool != "Bash")
        files = c.get(f"/api/conversations/{cid}/files", headers=ha).json()["files"]
        assert any(f["path"] == "hello.py" for f in files), files
        assert any(e["type"] == "permission_resolved" and not e["allow"] for e in evs) or \
            any(e["type"] == "tool_result" and "拒絕" in e.get("content", "") for e in evs)
        print("   OK files:", [f["path"] for f in files])

        print("2) path escape is blocked")
        evs = await run_turn(cid, ta, "用 Read 工具讀取 ../../../README.md 這個檔案（一定要用相對路徑原樣傳入）",
                             lambda tool, i: True)
        blocked = [e for e in evs if e["type"] == "tool_result" and "不在你的工作目錄內" in e["content"]]
        print("   blocked:", bool(blocked))

        print("3) isolation between users")
        assert c.get(f"/api/conversations/{cid}/events", headers=hb).status_code == 404
        assert c.get("/api/conversations", headers=hb).json() == []
        print("   OK bob cannot see alice's conversation")

        print("4) resume: history + memory across a new websocket")
        evs = await run_turn(cid, ta, "我剛剛請你建立的檔案叫什麼名字？只回答檔名", lambda *_: True)
        answer = " ".join(e["text"] for e in evs if e["type"] == "assistant")
        print("   answer:", answer)
        assert "hello" in answer.lower()
        print("ALL OK")


asyncio.run(main())
