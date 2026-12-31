from fastapi import APIRouter, Depends, Header

import app.projects
from app.api.routes import (
    accounts,
    analytics,
    datasets,
    feedback,
    login,
    machines,
    misc,
    orgs,
    projects,
    references,
    storage,
    users,
)
from app.api.routes.projects import releases


async def set_link_token(
    token: str | None = Header(
        default=None, alias="X-Access-Link-Token", include_in_schema=False
    ),
) -> None:
    """Keep a request's access link token for checking access to projects,
    set in the request's own context, since it's async, and out of the API's
    schema, since the frontend adds it to every request about the project
    the link is for."""
    app.projects.link_token.set(token)


api_router = APIRouter(dependencies=[Depends(set_link_token)])
api_router.include_router(accounts.router, tags=["accounts"])
api_router.include_router(analytics.router, tags=["analytics"])
api_router.include_router(login.router, tags=["login"])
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
