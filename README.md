# VHarness

瀏覽器版的本地 coding agent：**Claude Agent SDK (Python) + 內網 Gemma 4**，支援多用戶。

```
Browser (web/) ──HTTP/WebSocket──► FastAPI (server/)
                                     ├─ auth.py      登入、註冊、JWT
                                     ├─ routes.py    REST / WebSocket API
                                     ├─ sessions.py  管理所有對話的 agent、閒置回收
                                     │    └─ agent.py  每個對話一個 Claude Code CLI 子行程、權限確認、路徑限制
                                     ├─ tools.py     自訂工具（寄信…）
                                     ├─ uploads.py   上傳檔案、抽文字
                                     └─ db.py        SQLite（users / conversations / events / audit_logs）
                                              │ ANTHROPIC_BASE_URL
                                              ▼
                           vLLM gemma-4-26B-A4B-it  http://172.31.0.160:9000/v1/messages
```

## 目錄結構
```
VHarness/
├─ server/            後端（Python）
├─ web/               前端（React + Vite）
├─ plugins/           平台共用的 Claude 外掛（skills），所有用戶都會載入
├─ tests/             端對端測試
├─ requirements.txt   後端依賴（安裝到根目錄的 .venv/）
├─ start.ps1          一鍵啟動
├─ .env               設定（從 .env.example 複製）
└─ data/              執行期間產生的所有資料（自動產生；備份只要複製這個資料夾）
   ├─ vharness.db     資料庫：帳號、對話紀錄、稽核紀錄
   ├─ claude_home/    各用戶的 Claude Code 狀態（對話記憶）
   └─ workspaces/     各對話的工作目錄：agent 寫的檔案、上傳的檔案
```
> 要搬移 `data/` 的位置時要注意：Claude Code 是用工作目錄的完整路徑來存放對話記憶，所以搬移後舊對話的記憶會對不上，必須把 `claude_home/u*/projects/` 底下的資料夾一起改成新路徑的名稱。

vLLM 原生支援 Anthropic `/v1/messages`，並把 `claude-*` 模型名稱對應到 Gemma 4，所以**不需要 LiteLLM 轉換層**。
如果之後要換成只提供 OpenAI API 的模型，在中間加一層 LiteLLM，再把 `VH_LLM_BASE_URL` 指向它即可。

## 啟動

```powershell
.\start.ps1          # 第一次執行會自動安裝依賴並建置前端
```
接著打開 http://127.0.0.1:8000 。**系統第一次啟動時會自動建立管理員帳號 `admin`，密碼也是 `admin`**，之後註冊的帳號都是一般使用者。部署給別人用之前，記得先改掉這組預設帳密：在 `.env` 設定 `VH_ADMIN_USERNAME` 和 `VH_ADMIN_PASSWORD`，這兩個值只在建立初始帳號時使用。

手動啟動（在 VHarness 資料夾執行）：
```powershell
.venv\Scripts\python -m server
```

開發模式（前端熱更新）：
```powershell
.venv\Scripts\python -m server     # 終端 1
cd web; npm run dev                # 終端 2 → http://localhost:5173
```
> Windows 上不要用 `uvicorn --reload`：它會改用 selector event loop，沒辦法啟動 agent 子行程。

## 功能
- 帳號登入；每個用戶的對話、工作目錄、Claude 設定目錄（`data/claude_home/u<id>`）彼此隔離
- 每個對話有自己的工作目錄 `data/workspaces/u<id>/c<對話id>/`，刪除對話時會一起刪除。按「新對話」不會馬上建立對話，送出第一則訊息時才建立，所以不會留下空白對話。
- 串流回覆、工具呼叫卡片（Edit 會顯示 diff）、檔案瀏覽
- 權限：Read/Glob/Grep 自動允許；Write/Edit/Bash 會跳出確認，可以選「本對話一律允許」或打開「自動允許編輯」
- PreToolUse hook 會擋下工作目錄以外的檔案存取，所有允許、拒絕、阻擋都記在 `audit_logs`
- 重新整理或重啟伺服器後，對話可以接續（SDK `resume`）；有「停止」按鈕可以中斷
- 閒置 15 分鐘的 agent 子行程會被回收，每個用戶最多同時開 3 個

## 上傳圖片與文件
點輸入框左下角的 ＋、把檔案拖放到輸入框，或直接貼上截圖（Ctrl+V）。檔案會存到工作目錄的 `uploads/`。
- **圖片**（png/jpg/gif/webp，5MB 以內）會直接附在訊息裡給 Gemma 4 看。
- **PDF / Word / Excel / PowerPoint** 會在上傳時抽出文字，另存成 `<檔名>.txt`。3 萬字以內的內容會直接附在訊息裡；超過的話，agent 會用 Read 工具分段讀取。
- 文字檔和程式碼檔直接附上內容。其他二進位檔只告訴 agent 檔案路徑。
- 單一檔案上限 20MB，一則訊息最多附 10 個檔案。
- 掃描版 PDF 裡的內容是圖片，抽不出文字。這種檔案可以改成截圖上傳。

## 寄送郵件（`send_email` 工具）
在 `.env` 設定 `VH_SMTP_HOST`、`VH_SMTP_PORT`、`VH_SMTP_SECURITY`、`VH_SMTP_USERNAME`、`VH_SMTP_PASSWORD`、`VH_SMTP_FROM`，重啟後就能用。直接用一般對話請 agent 寄信，例如「把 report.txt 寄給 bob@company.com」。
- **每次寄信都要人工確認**：確認卡片會顯示收件人、副本、主旨、內文、附件。這個工具不能設成「一律允許」，「自動允許編輯」也不包含它。
- 附件只能選工作目錄內的檔案，總大小上限 10MB；收件人最多 20 位。
- 用 `VH_SMTP_ALLOWED_DOMAINS=company.com` 可以只允許寄給公司網域。
- 每封信都會加上 `X-VHarness-User` header 和頁尾，標明是由哪位使用者透過 AI 助理寄出；每次允許或拒絕都會記在 `audit_logs`。

## Skills（平台共用）
skill 使用 Claude 的標準外掛格式，放在 `plugins/` 底下。**所有用戶的 agent 都會載入同一份**：
```
plugins/
└─ vharness/                         外掛（資料夾名稱隨意）
   ├─ .claude-plugin/plugin.json     固定：{"name": "vharness", ...}，name 會成為 skill 的前綴
   └─ skills/                        固定：一定要叫 skills（複數）
      └─ sending-emails/             skill 名稱：小寫英文加連字號
         └─ SKILL.md                 固定：檔名必須大寫（Linux 會分大小寫）
```
**新增 skill：** 在 `skills/` 底下建一個資料夾，放一份 `SKILL.md`。開頭要有 `name` 和 `description`，agent 是看 `description` 來判斷什麼時候該用這個 skill。放好後**開新對話就會生效**，不用重啟服務。要分部門管理的話，可以在 `plugins/` 底下再建一個外掛，例如 `plugins/sales/`。
- **觸發方式：** agent 會依描述自動使用，使用者也可以輸入 `/vharness:sending-emails ...` 手動指定。
- **只會載入 `plugins/` 裡的 skill：** Claude Code 內建的 skill 不會出現。
- **只是讓 agent 看到的清單，不是安全機制：** skill 檔案 agent 讀得到，**不要在 skill 裡放密碼或金鑰**。

## 擴充：串接公司內部系統
在 [server/tools.py](server/tools.py) 用 `@tool` 加自訂工具。這些工具是每個 session 各自建立的，所以拿得到目前用戶的身分，可以帶該用戶的權限去呼叫內部 API。
外部的 MCP server（Jira、DB、文件庫）則加到 [server/agent.py](server/agent.py) 的 `mcp_servers`。

## 測試
```powershell
.venv\Scripts\python tests\e2e_smoke.py   # 需要先啟動服務
```
這支測試會驗證：寫檔需要確認、拒絕 Bash、路徑越界被擋、用戶之間隔離、對話接續。

## 部署到伺服器 / 企業版 Roadmap
- `docker compose up -d --build`。部署前一定要在 `.env` 設好 `VH_JWT_SECRET`，前面加 Nginx 做 HTTPS（WebSocket 要記得設 upgrade header）。
- **安全性**：目前 Bash 是以後端行程的身分在主機上執行，只靠人工確認把關。正式開放給別人用之前，應該讓每個用戶在獨立的容器或沙盒中執行 agent。
- 登入改接 OIDC/AD SSO，加上 RBAC（`User.role` 已經預留）。
- 資料庫換 Postgres（`VH_DATABASE_URL`）。要開多個 worker 時，需要 sticky session，或把 session 狀態搬到 Redis。
- 配額與用量統計：可以在 LLM 前面加 LiteLLM，或直接統計 `events` 裡 `result` 事件記錄的 token 數。
