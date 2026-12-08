import logging
import warnings
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .auth import ensure_initial_admin
from .config import ROOT, settings
from .db import init_db
from .routes import api
from .sessions import manager
from .uploads import inside

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("vharness")
# Read-only tools are auto-allowed on purpose (agent.py); the SDK warns about that on every session.
warnings.filterwarnings("ignore", message="can_use_tool will not be invoked")


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    await ensure_initial_admin()
    if settings.jwt_secret == "change-me-in-.env":
        log.warning("VH_JWT_SECRET 使用預設值，部署到伺服器前務必在 .env 設定！")
    manager.start()
    log.info("LLM endpoint: %s  model: %s", settings.llm_base_url, settings.llm_model)
    yield
    await manager.shutdown()


app = FastAPI(title="VHarness", lifespan=lifespan)
app.include_router(api)

DIST = ROOT / "web" / "dist"
if DIST.exists():
    app.mount("/assets", StaticFiles(directory=DIST / "assets"), name="assets")

    @app.get("/{path:path}")
    async def spa(path: str):
        if path.startswith("api/"):  # unknown API route: a real 404, not the HTML page
            raise HTTPException(404, "Not Found")
        # `inside` blocks ../ escapes (e.g. /..%2F.env); anything else falls back to the SPA.
        f = DIST / path
        return FileResponse(f if path and inside(DIST, path) and f.is_file() else DIST / "index.html")
