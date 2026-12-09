from fastapi import APIRouter

from app.api.v1 import containers, dashboard, mdm, orders, revisions

api_router = APIRouter()
api_router.include_router(dashboard.router, prefix="/dashboard", tags=["dashboard"])
api_router.include_router(mdm.router, prefix="/mdm", tags=["mdm"])
api_router.include_router(orders.router, prefix="/orders", tags=["orders"])
api_router.include_router(containers.router, prefix="/containers", tags=["containers"])
api_router.include_router(revisions.router, prefix="/revisions", tags=["revisions"])
