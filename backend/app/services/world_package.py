"""Validate an untrusted world ZIP and stage its assets without altering the package text."""
import hashlib
import io
import json
import re
import stat
import unicodedata
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
import yaml

MAX_ZIP = 100 * 1024 * 1024
MAX_UNPACKED = 256 * 1024 * 1024
MAX_FILES = 5000
MAX_MARKDOWN = 4 * 1024 * 1024
WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
                    *(f"LPT{i}" for i in range(1, 10))}


class InvalidWorldPackage(ValueError):
    pass


def safe_path(value, *, directory=False):
    if not isinstance(value, str) or not value or len(value) > 1024 or "\\" in value or "\x00" in value:
        raise InvalidWorldPackage("Недопустимый путь в пакете мира")
    raw = value.rstrip("/") if directory else value
    parts = raw.split("/")
    if any(not p or p in (".", "..") or p[-1] in (" ", ".") or ":" in p
           or any(ord(c) < 32 for c in p) or p.split(".")[0].upper() in WINDOWS_RESERVED for p in parts):
        raise InvalidWorldPackage("Недопустимый путь в пакете мира")
    return PurePosixPath(raw).as_posix()


def under(path, root):
    return path == root or path.startswith(root + "/")


def manifest_schema(manifest):
    if not isinstance(manifest, dict) or type(manifest.get("schema_version")) is not int or manifest["schema_version"] != 1:
        raise InvalidWorldPackage("Неподдерживаемая версия world.json")
    if not all(isinstance(manifest.get(k), str) and manifest[k].strip() for k in ("id", "title")):
        raise InvalidWorldPackage("В world.json нужны id и title")
    if len(manifest["id"]) > 128 or len(manifest["title"]) > 256:
        raise InvalidWorldPackage("Слишком длинное название или ID мира")
    archive = manifest.get("archive")
    if not isinstance(archive, dict):
        raise InvalidWorldPackage("Не указан архив мира")
    root = safe_path(archive.get("root"))
    entry = safe_path(archive.get("entry"))
    if not entry.startswith(root + "/") or not entry.lower().endswith(".md"):
        raise InvalidWorldPackage("Главная страница должна находиться внутри архива")
    assets = manifest.get("assets", [])
    sections = manifest.get("sections", [])
    if not isinstance(assets, list) or not isinstance(sections, list):
        raise InvalidWorldPackage("Некорректные разделы или вложения мира")
    asset_roots = [safe_path(p) for p in assets]
    if len(set(asset_roots)) != len(asset_roots) or any(under(root, p) or under(p, root) for p in asset_roots):
        raise InvalidWorldPackage("Пути вложений пересекаются с архивом")
    for section in sections:
        if not isinstance(section, dict) or not isinstance(section.get("title"), str) or not section["title"].strip():
            raise InvalidWorldPackage("Некорректный раздел мира")
        path = safe_path(section.get("path"))
        if not path.startswith(root + "/"):
            raise InvalidWorldPackage("Раздел должен находиться внутри архива")
    if "version" in manifest and (not isinstance(manifest["version"], str) or not manifest["version"].strip()):
        raise InvalidWorldPackage("Некорректная версия в world.json")
    return root, entry, asset_roots


@dataclass
class Package:
    manifest: dict
    documents: list[dict]
    checksum: str


def parse_package(payload: bytes, stage: Path) -> Package:
    if len(payload) > MAX_ZIP:
        raise InvalidWorldPackage("ZIP превышает допустимый размер")
    checksum = hashlib.sha256(payload).hexdigest()
    try:
        archive = zipfile.ZipFile(io.BytesIO(payload))
    except (OSError, zipfile.BadZipFile) as exc:
        raise InvalidWorldPackage("Файл не является корректным ZIP") from exc
    with archive:
        infos = [i for i in archive.infolist() if not i.is_dir()]
        if not infos or len(infos) > MAX_FILES or sum(i.file_size for i in infos) > MAX_UNPACKED:
            raise InvalidWorldPackage("Слишком большой пакет мира")
        normalized = []
        for info in infos:
            if stat.S_ISLNK(info.external_attr >> 16):
                raise InvalidWorldPackage("Символические ссылки в ZIP не поддерживаются")
            normalized.append((safe_path(info.filename), info))
        names = [name for name, _ in normalized]
        if "world.json" in names:
            prefix = ""
        else:
            roots = {name.split("/")[0] for name in names}
            if len(roots) != 1 or any("/" not in name for name in names):
                raise InvalidWorldPackage("world.json не найден в корне ZIP")
            prefix = roots.pop() + "/"
        files = {}
        seen = set()
        for name, info in normalized:
            relative = name[len(prefix):] if prefix else name
            if not relative:
                continue
            folded = unicodedata.normalize("NFC", relative).casefold()
            if folded in seen:
                raise InvalidWorldPackage("В ZIP повторяется путь файла")
            seen.add(folded)
            files[relative] = info
        if "world.json" not in files or files["world.json"].file_size > 64 * 1024:
            raise InvalidWorldPackage("Отсутствует world.json")
        try:
            manifest = json.loads(archive.read(files["world.json"]).decode("utf-8-sig"))
        except (ValueError, UnicodeError) as exc:
            raise InvalidWorldPackage("world.json должен быть корректным UTF-8 JSON") from exc
        root, entry, asset_roots = manifest_schema(manifest)
        if entry not in files:
            raise InvalidWorldPackage("Главная страница архива не найдена")
        documents = []
        entity_ids = set()
        for path, info in files.items():
            if path.startswith(root + "/"):
                if not path.lower().endswith(".md"):
                    continue
                if info.file_size > MAX_MARKDOWN:
                    raise InvalidWorldPackage("Слишком большой Markdown-документ")
                try:
                    raw = archive.read(info).decode("utf-8")
                    lines = raw.removeprefix("\ufeff").splitlines(keepends=True)
                    if not lines or lines[0].strip() != "---":
                        raise InvalidWorldPackage(f"Нет frontmatter: {path}")
                    end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
                    meta = yaml.safe_load("".join(lines[1:end]))
                except (UnicodeError, StopIteration, yaml.YAMLError) as exc:
                    raise InvalidWorldPackage(f"Некорректный frontmatter: {path}") from exc
                if not isinstance(meta, dict) or not isinstance(meta.get("id"), str) or not meta["id"].strip():
                    raise InvalidWorldPackage(f"Нет ID документа: {path}")
                entity_id = meta["id"]
                if len(entity_id) > 128 or entity_id in entity_ids:
                    raise InvalidWorldPackage(f"Повторяющийся или длинный ID документа: {entity_id}")
                entity_ids.add(entity_id)
                try:
                    json.dumps(meta, ensure_ascii=False)
                except (TypeError, ValueError) as exc:
                    raise InvalidWorldPackage(f"Поля frontmatter не совместимы с JSON: {path}") from exc
                title = meta.get("title") or PurePosixPath(path).stem
                if not isinstance(title, str) or len(title) > 256:
                    raise InvalidWorldPackage(f"Некорректный заголовок документа: {path}")
                documents.append({"entity_id": entity_id, "path": path, "title": title,
                                  "content": raw, "frontmatter": meta})
            elif any(path.startswith(asset_root + "/") for asset_root in asset_roots):
                target = stage.joinpath(*PurePosixPath(path).parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as source, target.open("wb") as dest:
                    while chunk := source.read(1024 * 1024):
                        dest.write(chunk)
        if not documents:
            raise InvalidWorldPackage("Архив не содержит Markdown-документов")
        return Package(manifest, documents, checksum)
