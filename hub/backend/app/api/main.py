from fastapi import APIRouter

from app.api.routes import (
    accounts,
    analytics,
    datasets,
    feedback,
    login,
    machines,
    mcp,
    misc,
    orgs,
    projects,
    references,
    storage,
    users,
)
from app.api.routes.projects import releases

api_router = APIRouter()
api_router.include_router(accounts.router, tags=["accounts"])
api_router.include_router(analytics.router, tags=["analytics"])
api_router.include_router(login.router, tags=["login"])
api_router.include_router(mcp.router, tags=["mcp"])
api_router.include_router(users.router, tags=["users"])
api_router.include_router(misc.router, tags=["misc"])
api_router.include_router(projects.router, tags=["projects"])
api_router.include_router(references.router, tags=["references"])
api_router.include_router(releases.router, tags=["releases"])
api_router.include_router(orgs.router, tags=["orgs"])
api_router.include_router(datasets.router, tags=["datasets"])
api_router.include_router(feedback.router, tags=["feedback"])
api_router.include_router(storage.router, tags=["storage"])
api_router.include_router(machines.router, tags=["machines"])
