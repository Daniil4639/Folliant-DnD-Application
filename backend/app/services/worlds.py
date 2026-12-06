"""World catalogue, GitHub source and immutable package installation."""
import asyncio
import os
import re
import shutil
import tempfile
import zipfile
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4
import httpx
from sqlalchemy import select, func, cast, LargeBinary
from backend.app.config import settings
from backend.app.config import character_helper_logger
from backend.app.db.session import write_transaction
from backend.app.models.world import World, WorldVersion, ArchiveDocument
from backend.app.models.user import User
from .world_package import MAX_ZIP, InvalidWorldPackage, parse_package


class WorldNotFound(Exception):
    pass


class WorldConflict(Exception):
    pass


def view(record):
    return {col.name: getattr(record, col.name) for col in record.__table__.columns}


def repository(value):
    if not isinstance(value, str):
        raise InvalidWorldPackage("Некорректный адрес репозитория")
    parts = urlsplit(value)
    chunks = parts.path.strip("/").removesuffix(".git").split("/")
    try:
        port = parts.port
    except ValueError as exc:
        raise InvalidWorldPackage("Некорректный адрес репозитория") from exc
    if (parts.scheme != "https" or parts.hostname != "github.com" or port is not None
            or parts.username or parts.password or parts.query or parts.fragment or len(chunks) != 2
            or not all(re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", part) for part in chunks)):
        raise InvalidWorldPackage("Укажите публичный репозиторий github.com/владелец/имя")
    return f"https://github.com/{chunks[0].lower()}/{chunks[1].lower()}"


class GitHubWorldSource:
    async def _json(self, url):
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                response = await client.get(url, headers={"Accept": "application/vnd.github+json"})
                if response.status_code in (403, 429) and response.headers.get("x-ratelimit-remaining") == "0":
                    raise InvalidWorldPackage("Превышен лимит запросов GitHub. Повторите позже")
                response.raise_for_status()
                return response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise InvalidWorldPackage("GitHub недоступен или репозиторий не найден") from exc

    async def tags(self, repo, page=1):
        owner, name = repository(repo).removeprefix("https://github.com/").split("/")
        if not 1 <= page <= 100:
            raise InvalidWorldPackage("Неверная страница списка тегов")
        url = f"https://api.github.com/repos/{owner}/{name}/tags?per_page=100&page={page}"
        rows = await self._json(url)
        if not isinstance(rows, list):
            raise InvalidWorldPackage("GitHub вернул некорректный список тегов")
        items = [{"name": row["name"], "commit_sha": row["commit"]["sha"]} for row in rows]
        return {"items": items, "next_page": page + 1 if len(items) == 100 else None}

    async def resolve_tag(self, repo, tag):
        for page in range(1, 101):
            listing = await self.tags(repo, page)
            found = next((item for item in listing["items"] if item["name"] == tag), None)
            if found:
                return found["commit_sha"]
            if not listing["next_page"]:
                break
        raise WorldNotFound("Тег не найден в репозитории")

    async def archive(self, repo, sha):
        if not re.fullmatch(r"[0-9a-fA-F]{40}", sha):
            raise InvalidWorldPackage("Некорректный SHA коммита")
        owner, name = repository(repo).removeprefix("https://github.com/").split("/")
        url = f"https://api.github.com/repos/{owner}/{name}/zipball/{sha}"
        try:
            async with httpx.AsyncClient(timeout=60, follow_redirects=False) as client:
                async with client.stream("GET", url, headers={"Accept": "application/vnd.github+json"}) as response:
                    if response.status_code in (301, 302, 307, 308):
                        location = response.headers.get("location", "")
                        target = urlsplit(location)
                        if target.scheme != "https" or target.hostname != "codeload.github.com":
                            raise InvalidWorldPackage("Недопустимый адрес архива GitHub")
                        url = location
                    else:
                        response.raise_for_status()
                        return await self._body(response)
                async with client.stream("GET", url) as download:
                    download.raise_for_status()
                    return await self._body(download)
        except httpx.HTTPError as exc:
            raise InvalidWorldPackage("Не удалось скачать архив GitHub") from exc

    @staticmethod
    async def _body(response):
        chunks, size = [], 0
        async for chunk in response.aiter_bytes():
            size += len(chunk)
            if size > MAX_ZIP:
                raise InvalidWorldPackage("ZIP превышает допустимый размер")
            chunks.append(chunk)
        return b"".join(chunks)


class WorldService:
    def __init__(self, sessions, storage=None, github=None):
        self.sessions = sessions
        self.storage = Path(storage or settings.worlds_path).resolve()
        self.github = github or GitHubWorldSource()
        self._storage_override = storage is not None
        self._storage_lock = asyncio.Lock()

    async def initialize_storage(self):
        """Use the profile setting; adopt the previous file-based setting once for older profiles."""
        async with self.sessions() as session:
            async with write_transaction(session):
                user = await session.get(User, 1)
                if user is None:
                    return
                if not user.world_storage_path:
                    user.world_storage_path = str(self.storage)
                    await session.flush()
                elif not self._storage_override and not settings.worlds_path_locked:
                    self.storage = Path(user.world_storage_path).expanduser().resolve()

    async def storage_info(self):
        def measure():
            total = 0
            if self.storage.exists():
                for base, _, files in os.walk(self.storage):
                    for name in files:
                        total += (Path(base) / name).stat().st_size
            return total
        files_size = await asyncio.to_thread(measure)
        async with self.sessions() as session:
            documents_size = await session.scalar(select(func.coalesce(func.sum(
                func.length(cast(ArchiveDocument.content, LargeBinary))), 0)))
        return {"path": str(self.storage), "size_bytes": files_size + int(documents_size or 0),
                "files_size_bytes": files_size, "locked": settings.worlds_path_locked}

    async def move_storage(self, requested_path):
        if settings.worlds_path_locked:
            raise WorldConflict("Путь задан через FOLLIANT_WORLDS_DIR и не меняется в интерфейсе")
        if not isinstance(requested_path, str) or not requested_path.strip() or "\x00" in requested_path:
            raise InvalidWorldPackage("Укажите абсолютный путь к каталогу")
        target = Path(requested_path.strip()).expanduser()
        if not target.is_absolute() or target.anchor == str(target):
            raise InvalidWorldPackage("Укажите абсолютный путь к отдельному каталогу")
        target = target.resolve()
        async with self._storage_lock:
            old = self.storage
            if target == old:
                return await self.storage_info()
            if target.is_relative_to(old) or old.is_relative_to(target):
                raise WorldConflict("Новый каталог не должен содержать прежний каталог")
            def transfer():
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists() and (not target.is_dir() or any(target.iterdir())):
                    raise WorldConflict("Новый каталог должен быть пустым")
                size = sum((Path(base) / name).stat().st_size for base, _, files in os.walk(old)
                           for name in files) if old.exists() else 0
                if shutil.disk_usage(target.parent).free < size + max(16 * 1024 * 1024, size // 20):
                    raise WorldConflict("На выбранном диске недостаточно места")
                stage = target.parent / (".folliant-worlds-" + uuid4().hex)
                stage.mkdir()
                try:
                    if old.exists():
                        shutil.copytree(old, stage, dirs_exist_ok=True)
                    copied = sum((Path(base) / name).stat().st_size for base, _, files in os.walk(stage)
                                 for name in files)
                    if copied != size:
                        raise OSError("Incomplete copy")
                    if target.exists():
                        target.rmdir()
                    stage.rename(target)
                finally:
                    if stage.exists():
                        shutil.rmtree(stage)
            try:
                await asyncio.to_thread(transfer)
            except OSError as exc:
                raise WorldConflict("Не удалось перенести файлы в выбранный каталог") from exc
            try:
                async with self.sessions() as session:
                    async with write_transaction(session):
                        user = await session.get(User, 1)
                        if user is None:
                            raise WorldConflict("Сначала создайте профиль")
                        user.world_storage_path = str(target)
                        await session.flush()
            except Exception:
                await asyncio.to_thread(shutil.rmtree, target)
                raise
            self.storage = target
            warning = None
            if old.exists():
                try:
                    await asyncio.to_thread(shutil.rmtree, old)
                except OSError:
                    character_helper_logger.warning("Previous world directory could not be removed: %s", old)
                    warning = "Новый каталог используется, но старый не удалось удалить автоматически"
            return {**await self.storage_info(), "warning": warning}

    def official_source(self):
        return {"title": "Ноксель", "repository_url": settings.official_world_repository}

    async def reconcile_storage(self):
        """Remove staging and uncommitted version directories left by an interrupted import."""
        async with self.sessions() as session:
            known = set((await session.scalars(select(WorldVersion.assets_path))).all())
        def cleanup():
            self.storage.mkdir(parents=True, exist_ok=True)
            staging = self.storage / ".staging"
            if staging.exists():
                for child in staging.iterdir():
                    if child.is_dir() and child.name.startswith("world-") and child.resolve().is_relative_to(self.storage):
                        shutil.rmtree(child)
            for world in self.storage.iterdir():
                if not world.is_dir() or not re.fullmatch(r"[0-9a-f]{32}", world.name):
                    continue
                versions = world / "versions"
                if not versions.is_dir():
                    continue
                for item in versions.iterdir():
                    if (item.is_dir() and re.fullmatch(r"[0-9a-f]{32}", item.name)
                            and item.relative_to(self.storage).as_posix() not in known
                            and item.resolve().is_relative_to(self.storage)):
                        shutil.rmtree(item)
        try:
            await asyncio.to_thread(cleanup)
        except OSError:
            character_helper_logger.warning("Could not clean unfinished world import")

    async def list(self):
        async with self.sessions() as session:
            worlds = (await session.scalars(select(World).order_by(World.created_at, World.id))).all()
            active_ids = [world.active_version_id for world in worlds if world.active_version_id]
            active = {v.id: v for v in (await session.scalars(select(WorldVersion).where(
                WorldVersion.id.in_(active_ids)))).all()} if active_ids else {}
            return [{**view(world), "active_version": active[world.active_version_id].version
                     if world.active_version_id in active else None} for world in worlds]

    async def get(self, world_id):
        async with self.sessions() as session:
            world = await session.get(World, world_id)
            if world is None:
                raise WorldNotFound("Мир не найден")
            return view(world)

    async def versions(self, world_id):
        async with self.sessions() as session:
            if await session.get(World, world_id) is None:
                raise WorldNotFound("Мир не найден")
            rows = (await session.scalars(select(WorldVersion).where(WorldVersion.world_id == world_id)
                                          .order_by(WorldVersion.installed_at.desc()))).all()
            return [view(row) for row in rows]

    async def entry(self, world_id):
        async with self.sessions() as session:
            world = await session.get(World, world_id)
            if world is None or not world.active_version_id:
                raise WorldNotFound("Активная версия мира не найдена")
            version = await session.get(WorldVersion, world.active_version_id)
            path = version.manifest["archive"]["entry"]
            document = await session.scalar(select(ArchiveDocument).where(
                ArchiveDocument.world_version_id == version.id, ArchiveDocument.path == path))
            if document is None:
                raise WorldNotFound("Главная страница архива не найдена")
            return view(document)

    async def activate(self, world_id, version_id):
        async with self.sessions() as session:
            async with write_transaction(session, lock_model=World):
                world = await session.get(World, world_id)
                version = await session.get(WorldVersion, version_id)
                if world is None or version is None or version.world_id != world_id:
                    raise WorldNotFound("Версия мира не найдена")
                world.active_version_id = version_id
                await session.flush()
                return view(world)

    async def install_local(self, payload, version=None, world_id=None):
        return await self._install(payload, "local", version, world_id, None, None)

    async def install_github(self, repo, tag, world_id=None):
        repo = repository(repo)
        if not isinstance(tag, str) or not tag or len(tag) > 128:
            raise InvalidWorldPackage("Выберите тег версии")
        sha = await self.github.resolve_tag(repo, tag)
        payload = await self.github.archive(repo, sha)
        return await self._install(payload, "github", tag, world_id, repo, sha)

    async def _install(self, payload, source, requested_version, world_id, repo, sha):
        async with self._storage_lock:
            return await self._install_locked(payload, source, requested_version, world_id, repo, sha)

    async def _install_locked(self, payload, source, requested_version, world_id, repo, sha):
        self.storage.mkdir(parents=True, exist_ok=True)
        staging_root = self.storage / ".staging"
        staging_root.mkdir(exist_ok=True)
        stage = Path(tempfile.mkdtemp(prefix="world-", dir=staging_root)).resolve()
        version_id = uuid4().hex
        destination = None
        moved = False
        committed = False
        try:
            package = await asyncio.to_thread(parse_package, payload, stage)
            version_name = requested_version or package.manifest.get("version")
            if not isinstance(version_name, str) or not version_name.strip() or len(version_name) > 128:
                raise InvalidWorldPackage("Укажите название версии мира")
            version_name = version_name.strip()
            async with self.sessions() as session:
                async with write_transaction(session, lock_model=World):
                    world = await session.get(World, world_id) if world_id else None
                    if world_id and world is None:
                        raise WorldNotFound("Мир не найден")
                    if world is None and source == "github":
                        world = await session.scalar(select(World).where(
                            World.source_type == "github", World.repository_url == repo))
                    if world is None and source == "local":
                        duplicate = await session.scalar(select(WorldVersion).join(
                            World, World.id == WorldVersion.world_id).where(
                            World.source_type == "local", WorldVersion.checksum == package.checksum))
                        if duplicate is not None:
                            return {"world": view(await session.get(World, duplicate.world_id)), "version": view(duplicate)}
                    if world is not None:
                        if (world.source_type != source or world.manifest_id != package.manifest["id"]
                                or (source == "github" and world.repository_url.casefold() != repo.casefold())):
                            raise WorldConflict("Пакет не соответствует выбранному миру")
                        versions = (await session.scalars(select(WorldVersion).where(
                            WorldVersion.world_id == world.id))).all()
                        for item in versions:
                            if source == "github" and item.version == version_name and item.commit_sha == sha:
                                return {"world": view(world), "version": view(item)}
                            if source == "local" and item.version == version_name:
                                if item.checksum == package.checksum:
                                    return {"world": view(world), "version": view(item)}
                                raise WorldConflict("Название локальной версии уже используется")
                    else:
                        world = World(id=uuid4().hex, manifest_id=package.manifest["id"],
                                      title=package.manifest["title"], source_type=source,
                                      repository_url=repo,
                                      is_official=bool(repo and repo.casefold() == settings.official_world_repository.casefold()))
                        session.add(world)
                        await session.flush()
                    relative = Path(world.id) / "versions" / version_id
                    destination = (self.storage / relative).resolve()
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    if destination.exists():
                        raise WorldConflict("Версия уже существует")
                    version = WorldVersion(id=version_id, world_id=world.id, version=version_name,
                                           commit_sha=sha, checksum=package.checksum,
                                           manifest=package.manifest, assets_path=relative.as_posix())
                    session.add(version)
                    await session.flush()
                    session.add_all(ArchiveDocument(world_version_id=version_id, **doc) for doc in package.documents)
                    await session.flush()
                    await asyncio.to_thread(stage.rename, destination)
                    moved = True
                    world.active_version_id = world.active_version_id or version_id
                    await session.flush()
                    response = {"world": view(world), "version": view(version)}
                committed = True
                return response
        except (OSError, zipfile.BadZipFile) as exc:
            raise InvalidWorldPackage("Не удалось обработать ZIP-пакет") from exc
        finally:
            if not committed and moved and destination is not None and destination.exists():
                await asyncio.to_thread(shutil.rmtree, destination)
            if stage.exists():
                await asyncio.to_thread(shutil.rmtree, stage)

    async def delete_version(self, world_id, version_id):
        async with self._storage_lock:
            return await self._delete_version_locked(world_id, version_id)

    async def _delete_version_locked(self, world_id, version_id):
        async with self.sessions() as session:
            async with write_transaction(session, lock_model=World):
                world = await session.get(World, world_id)
                version = await session.get(WorldVersion, version_id)
                if world is None or version is None or version.world_id != world_id:
                    raise WorldNotFound("Версия мира не найдена")
                if world.active_version_id == version_id:
                    raise WorldConflict("Сначала выберите другую активную версию")
                relative = version.assets_path
                await session.delete(version)
        path = (self.storage / relative).resolve()
        if path.is_relative_to(self.storage) and path.exists():
            try:
                await asyncio.to_thread(shutil.rmtree, path)
            except OSError:
                character_helper_logger.warning("World version assets will be cleaned on next start")

    async def delete_world(self, world_id):
        async with self._storage_lock:
            return await self._delete_world_locked(world_id)

    async def _delete_world_locked(self, world_id):
        async with self.sessions() as session:
            async with write_transaction(session, lock_model=World):
                world = await session.get(World, world_id)
                if world is None:
                    raise WorldNotFound("Мир не найден")
                world.active_version_id = None
                await session.flush()
                for version in (await session.scalars(select(WorldVersion).where(
                        WorldVersion.world_id == world_id))).all():
                    await session.delete(version)
                await session.flush()
                await session.delete(world)
        path = (self.storage / world_id).resolve()
        if path.is_relative_to(self.storage) and path.exists():
            try:
                await asyncio.to_thread(shutil.rmtree, path)
            except OSError:
                character_helper_logger.warning("World assets will be cleaned on next start")
