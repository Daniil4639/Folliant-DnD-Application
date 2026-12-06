"""Local-only world library. ZIP uploads use a bounded raw request body."""
from fastapi import APIRouter, HTTPException, Request, Depends, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field
from backend.app.mcp_adapter.security import local_request_allowed
from backend.app.services.world_package import MAX_ZIP


def service(request: Request):
    if not local_request_allowed(request.scope):
        raise HTTPException(403, "World library accepts direct localhost connections only")
    return request.app.state.worlds


class GitHubInstall(BaseModel):
    repository_url: str = Field(max_length=512)
    tag: str = Field(min_length=1, max_length=128)
    world_id: str | None = None


class VersionChoice(BaseModel):
    version_id: str


class StorageChoice(BaseModel):
    path: str = Field(min_length=1, max_length=2048)


worlds_router = APIRouter(prefix="/api/worlds", tags=["Worlds"])


@worlds_router.get("")
async def listing(worlds=Depends(service)):
    return await worlds.list()


@worlds_router.get("/official")
async def official(worlds=Depends(service)):
    return worlds.official_source()


@worlds_router.get("/storage")
async def storage_info(worlds=Depends(service)):
    return await worlds.storage_info()


@worlds_router.patch("/storage")
async def move_storage(data: StorageChoice, worlds=Depends(service)):
    return await worlds.move_storage(data.path)


@worlds_router.get("/github/tags")
async def github_tags(repository_url: str, page: int = Query(1, ge=1, le=100), worlds=Depends(service)):
    return await worlds.github.tags(repository_url, page)


@worlds_router.post("/github/install", status_code=201)
async def install_github(data: GitHubInstall, worlds=Depends(service)):
    return await worlds.install_github(data.repository_url, data.tag, data.world_id)


@worlds_router.post("/import", status_code=201)
async def import_zip(request: Request, version: str | None = Query(None, max_length=128),
                     world_id: str | None = None, worlds=Depends(service)):
    if request.headers.get("content-type", "").split(";")[0] not in ("application/zip", "application/octet-stream"):
        raise HTTPException(415, "Отправьте ZIP-файл")
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_ZIP:
            raise HTTPException(413, "ZIP превышает допустимый размер")
        chunks.append(chunk)
    return await worlds.install_local(b"".join(chunks), version, world_id)


@worlds_router.get("/{world_id}")
async def get_world(world_id: str, worlds=Depends(service)):
    return await worlds.get(world_id)


@worlds_router.get("/{world_id}/versions")
async def versions(world_id: str, worlds=Depends(service)):
    return await worlds.versions(world_id)


@worlds_router.get("/{world_id}/entry")
async def entry(world_id: str, worlds=Depends(service)):
    return await worlds.entry(world_id)


@worlds_router.patch("/{world_id}/active")
async def activate(world_id: str, data: VersionChoice, worlds=Depends(service)):
    return await worlds.activate(world_id, data.version_id)


@worlds_router.delete("/{world_id}/versions/{version_id}", status_code=204)
async def delete_version(world_id: str, version_id: str, worlds=Depends(service)):
    await worlds.delete_version(world_id, version_id)
    return Response(status_code=204)


@worlds_router.delete("/{world_id}", status_code=204)
async def delete_world(world_id: str, worlds=Depends(service)):
    await worlds.delete_world(world_id)
    return Response(status_code=204)
