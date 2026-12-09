"""FastAPI application entrypoint."""

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app import models as _models  # noqa: F401
from app.api.v1 import api_router
from app.config import settings
from app.database import Base, SessionLocal, engine
from app.seed import seed_baseline


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings.ensure_runtime_dirs()
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        seed_baseline(db)
    yield


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="上海凤凰国际事业部 · 北美沃尔玛供应链订单校验、OR-Tools 智能算柜与 D7/D9 双态修订工作台",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health")
def health():
    return {"status": "ok", "app": settings.app_name, "version": settings.app_version}


app.include_router(api_router, prefix="/api/v1")
