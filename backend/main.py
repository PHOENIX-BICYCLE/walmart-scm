from contextlib import asynccontextmanager
from importlib.util import find_spec
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy.orm.exc import StaleDataError

from backend.core.db import SessionLocal
from backend.core.models import Batch, OrderSnapshot
from backend.core.router import router
from backend.core.seed_loader import run_seed


@asynccontextmanager
async def lifespan(app):
    run_seed()
    yield


app = FastAPI(title="凤凰国际供应链 v3", lifespan=lifespan)
app.include_router(router, prefix="/api/core")
modules = ["core"]
if find_spec("backend.agent") and find_spec("backend.agent.router"):
    from backend.agent.router import router as agent_router

    app.include_router(agent_router, prefix="/api/agent")
    modules.append("agent")


@app.exception_handler(StaleDataError)
async def stale(request, exc):
    return JSONResponse({"detail": "版本冲突，请刷新"}, status_code=409)


@app.get("/health")
def health():
    with SessionLocal() as db:
        return dict(
            status="ok",
            modules=modules,
            db=dict(
                batches=db.query(Batch).count(),
                snapshots=db.query(OrderSnapshot).count(),
            ),
        )


NO_CACHE_HEADERS = {
    "Cache-Control": "no-cache, no-store, must-revalidate",
    "Pragma": "no-cache",
    "Expires": "0",
}

dist = Path(__file__).resolve().parents[1] / "frontend" / "dist"
if (dist / "index.html").is_file():
    modules.append("frontend")

    @app.get("/{path:path}")
    def spa(path: str):
        file = (dist / path).resolve()
        if path.startswith("api/") or not file.is_relative_to(dist):
            raise HTTPException(404)
        target = file if file.is_file() else dist / "index.html"
        headers = NO_CACHE_HEADERS if target.suffix.lower() == ".html" else None
        return FileResponse(target, headers=headers)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8098)
