import io
import json
import tempfile
import shutil
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from sqlalchemy.ext.asyncio import async_sessionmaker
from backend.app.db.base import Base
from backend.app.db.session import make_engine
from backend.app.models import World, WorldVersion, ArchiveDocument
from backend.app.models.user import User
from backend.app.services.world_package import InvalidWorldPackage
from backend.app.services.worlds import WorldService, WorldConflict, WorldNotFound


def package(*, wrapper="", title="Мир", entity="world-one", name="entry.md", extra=None):
    manifest = {"schema_version": 1, "id": "one", "title": title,
                "archive": {"root": "Архив", "entry": f"Архив/{name}"},
                "assets": ["Вложения"], "sections": [{"title": "Люди", "path": "Архив/Люди"}]}
    files = {"world.json": json.dumps(manifest, ensure_ascii=False),
             f"Архив/{name}": f"---\nid: {entity}\ntype: world\nstatus: draft\naliases: []\n---\n\nТекст [[Город]].",
             "Вложения/картинка.png": b"PNG", "README.md": "outside archive"}
    files.update(extra or {})
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for path, content in files.items():
            archive.writestr(wrapper + path, content.encode() if isinstance(content, str) else content)
    return output.getvalue()


class FakeGitHub:
    def __init__(self):
        self.sha = "a" * 40
        self.payload = package(wrapper="repo-sha/")

    async def resolve_tag(self, repo, tag):
        if tag != "v0.0.1":
            raise WorldNotFound("Тег не найден")
        return self.sha

    async def archive(self, repo, sha):
        return self.payload


class WorldTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.engine = make_engine("sqlite+aiosqlite:///" + (root / "worlds.db").as_posix())
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.sessions() as session:
            session.add(User(id=1, username="test", timezone="UTC", timezone_mode="manual",
                             locale="ru-RU", world_storage_path=str(root / "files")))
            await session.commit()
        self.service = WorldService(self.sessions, root / "files", FakeGitHub())

    async def asyncTearDown(self):
        await self.engine.dispose()
        self.tmp.cleanup()

    async def test_local_import_versions_and_entry(self):
        payload = package()
        first = await self.service.install_local(payload, "v1")
        world_id = first["world"]["id"]
        self.assertEqual((await self.service.entry(world_id))["entity_id"], "world-one")
        self.assertEqual((await self.service.entry(world_id))["content"].splitlines()[-1], "Текст [[Город]].")
        self.assertEqual(len(await self.service.list()), 1)
        self.assertEqual((await self.service.install_local(payload, "v1"))["version"]["id"], first["version"]["id"])
        second = await self.service.install_local(package(extra={"Архив/Люди/Город.md":
            "---\nid: city-one\ntype: city\n---\nГород"}), "v2", world_id)
        self.assertEqual(len(await self.service.versions(world_id)), 2)
        self.assertEqual((await self.service.get(world_id))["active_version_id"], first["version"]["id"])
        await self.service.activate(world_id, second["version"]["id"])
        self.assertEqual((await self.service.entry(world_id))["entity_id"], "world-one")
        with self.assertRaises(WorldConflict):
            await self.service.delete_version(world_id, second["version"]["id"])
        await self.service.delete_version(world_id, first["version"]["id"])
        self.assertEqual(len(await self.service.versions(world_id)), 1)

    async def test_github_tag_moves_without_overwriting(self):
        repo = "https://github.com/Daniil4639/Folliant-Noxel-World-Vault"
        first = await self.service.install_github(repo, "v0.0.1")
        self.assertTrue(first["world"]["is_official"])
        self.assertEqual((await self.service.install_github(repo, "v0.0.1"))["version"]["id"], first["version"]["id"])
        self.service.github.sha = "b" * 40
        self.service.github.payload = package(wrapper="repo-other/")
        second = await self.service.install_github(repo, "v0.0.1")
        self.assertNotEqual(first["version"]["id"], second["version"]["id"])
        self.assertEqual(len(await self.service.versions(first["world"]["id"])), 2)

    async def test_rejects_bad_packages_without_partial_install(self):
        for payload in (b"not a zip", package(extra={"../escape.txt": "x"}),
                        package(extra={"Архив/clone.md": "---\nid: world-one\n---\nDuplicate"})):
            with self.assertRaises(InvalidWorldPackage):
                await self.service.install_local(payload, "v1")
        self.assertEqual(await self.service.list(), [])
        self.assertEqual(list((Path(self.tmp.name) / "files" / ".staging").iterdir()), [])

    async def test_local_worlds_with_same_manifest_id_are_independent(self):
        first = await self.service.install_local(package(), "v1")
        second = await self.service.install_local(package(title="Другой мир"), "v1")
        self.assertNotEqual(first["world"]["id"], second["world"]["id"])
        await self.service.delete_world(first["world"]["id"])
        self.assertEqual(len(await self.service.list()), 1)

    async def test_move_storage_preserves_installed_version(self):
        result = await self.service.install_local(package(), "v1")
        old = self.service.storage
        target = Path(self.tmp.name) / "new-files"
        info = await self.service.move_storage(str(target))
        self.assertEqual(info["path"], str(target.resolve()))
        self.assertGreater(info["size_bytes"], info["files_size_bytes"])
        self.assertFalse(old.exists())
        self.assertTrue((target / result["version"]["assets_path"] / "Вложения" / "картинка.png").exists())
        self.assertEqual((await self.service.entry(result["world"]["id"]))["entity_id"], "world-one")
        async with self.sessions() as session:
            self.assertEqual((await session.get(User, 1)).world_storage_path, str(target.resolve()))
        with self.assertRaises(WorldConflict):
            await self.service.move_storage(str(target / "nested"))

    async def test_move_storage_rejects_insufficient_space_without_changes(self):
        result = await self.service.install_local(package(), "v1")
        old = self.service.storage
        target = Path(self.tmp.name) / "too-small"
        no_space = type(shutil.disk_usage(self.tmp.name))(100, 100, 0)
        with patch("backend.app.services.worlds.shutil.disk_usage", return_value=no_space):
            with self.assertRaises(WorldConflict):
                await self.service.move_storage(str(target))
        self.assertTrue(old.exists())
        self.assertFalse(target.exists())
        async with self.sessions() as session:
            self.assertEqual((await session.get(User, 1)).world_storage_path, str(old))
        self.assertEqual(len(await self.service.versions(result["world"]["id"])), 1)

    async def test_existing_profile_adopts_previous_storage_path(self):
        async with self.sessions() as session:
            user = await session.get(User, 1)
            user.world_storage_path = None
            await session.commit()
        await self.service.initialize_storage()
        async with self.sessions() as session:
            self.assertEqual((await session.get(User, 1)).world_storage_path, str(self.service.storage))
        from unittest.mock import patch as patch_setting
        from backend.app.config import settings
        with patch_setting.object(settings, "worlds_path", Path(self.tmp.name) / "other"):
            restarted = WorldService(self.sessions)
        await restarted.initialize_storage()
        self.assertEqual(restarted.storage, self.service.storage)

    async def test_http_upload_and_local_access(self):
        import httpx
        from fastapi import FastAPI
        from backend.app.api.worlds_router import worlds_router
        from backend.app.api.errors import register_error_handlers
        app = FastAPI()
        app.state.worlds = self.service
        app.include_router(worlds_router)
        register_error_handlers(app)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(
                app=app, client=("127.0.0.1", 1234)), base_url="http://127.0.0.1") as client:
            response = await client.post("/api/worlds/import?version=v1", content=package(),
                                         headers={"content-type": "application/zip"})
            self.assertEqual(response.status_code, 201, response.text)
            world_id = response.json()["world"]["id"]
            self.assertEqual((await client.get("/api/worlds/" + world_id + "/entry")).json()["entity_id"], "world-one")
            self.assertEqual(len((await client.get("/api/worlds")).json()), 1)
            storage = (await client.get("/api/worlds/storage")).json()
            self.assertGreater(storage["size_bytes"], 0)
            target = Path(self.tmp.name) / "via-api"
            moved = await client.patch("/api/worlds/storage", json={"path": str(target)})
            self.assertEqual(moved.status_code, 200, moved.text)
            self.assertEqual(moved.json()["path"], str(target.resolve()))
            bad = await client.post("/api/worlds/import?version=v2", content=b"invalid",
                                    headers={"content-type": "application/zip"})
            self.assertEqual(bad.status_code, 422)
