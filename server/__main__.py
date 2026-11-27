# Entry point: `python -m server` (run from the VHarness folder).
# Don't add reload=True on Windows: it switches to a selector event loop that can't spawn the agent.
import uvicorn

from .config import settings

uvicorn.run("server.main:app", host=settings.host, port=settings.port)
