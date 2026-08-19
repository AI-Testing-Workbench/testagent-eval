from __future__ import annotations

import asyncio
import os
import shutil
import signal
import stat
import subprocess
import zipfile
from pathlib import Path, PurePosixPath
from typing import Optional
from uuid import uuid4

import psutil
from fastapi import UploadFile

from .settings import Settings
from .util import ConsoleError, inside, stamp, unlink


def allowed(value: Path, settings: Settings) -> Path:
    target = value.expanduser().resolve()
    if not target.is_dir():
        raise ConsoleError(f"Directory does not exist: {target}", 404, "source_not_found")
    if not settings.roots:
        raise ConsoleError("Directory sources are disabled. Set EVAL_ALLOWED_SOURCE_ROOTS to enable them.", 403, "directory_disabled")
    for root in settings.roots:
        try:
            target.relative_to(root)
            return target
        except ValueError:
            continue
    raise ConsoleError("Directory source is outside EVAL_ALLOWED_SOURCE_ROOTS.", 403, "source_forbidden")


def special(item: Path) -> bool:
    if item.is_symlink():
        return True
    return os.name == "nt" and bool(item.stat(follow_symlinks=False).st_file_attributes & 0x400)


def choices(root: Path) -> dict[str, object]:
    items = sorted(root.iterdir(), key=lambda value: value.name.lower())
    return {
        "directories": [item.name for item in items if item.is_dir() and not special(item)],
        "files": [item.name for item in items if item.is_file() and not special(item)],
    }


async def copy_upload(upload: UploadFile, target: Path, limit: int) -> None:
    total = 0
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("wb") as file:
        while True:
            chunk = await upload.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > limit:
                file.close()
                unlink(target)
                raise ConsoleError(f"Upload exceeds the {limit} byte limit.", 413, "upload_too_large")
            file.write(chunk)


def member(info: zipfile.ZipInfo) -> PurePosixPath:
    path = PurePosixPath(info.filename.replace("\\", "/"))
    if path.is_absolute() or ".." in path.parts or not path.parts or ":" in path.parts[0]:
        raise ConsoleError(f"Unsafe ZIP member: {info.filename}", 400, "unsafe_zip")
    if info.create_system == 3 and stat.S_ISLNK(info.external_attr >> 16):
        raise ConsoleError(f"Symbolic links are not allowed in ZIP uploads: {info.filename}", 400, "unsafe_zip")
    return path


def extract(archive: Path, target: Path, settings: Settings) -> Path:
    total = 0
    try:
        file = zipfile.ZipFile(archive)
    except (OSError, zipfile.BadZipFile) as err:
        raise ConsoleError(f"Unable to read ZIP archive: {err}", 400, "invalid_zip") from err
    with file:
        infos = file.infolist()
        if len(infos) > settings.zip_members:
            raise ConsoleError("ZIP contains too many members.", 413, "zip_too_large")
        for info in infos:
            path = member(info)
            total += info.file_size
            if total > settings.zip_limit:
                raise ConsoleError("ZIP expands beyond the configured size limit.", 413, "zip_too_large")
            output = inside(target, target / Path(*path.parts), "ZIP member")
            if info.is_dir():
                output.mkdir(parents=True, exist_ok=True)
                continue
            output.parent.mkdir(parents=True, exist_ok=True)
            with file.open(info) as source, output.open("wb") as destination:
                shutil.copyfileobj(source, destination, 1024 * 1024)
    entries = [item for item in target.iterdir() if item.name != "__MACOSX"]
    return entries[0] if len(entries) == 1 and entries[0].is_dir() else target


async def stop(process: asyncio.subprocess.Process) -> None:
    if process.returncode is not None:
        return
    try:
        if os.name == "nt":
            root = psutil.Process(process.pid)
            for item in root.children(recursive=True):
                item.kill()
            root.kill()
        else:
            os.killpg(process.pid, signal.SIGTERM)
    except (OSError, psutil.Error):
        pass
    try:
        await asyncio.wait_for(process.wait(), timeout=5)
        return
    except asyncio.TimeoutError:
        pass
    try:
        if os.name == "nt":
            process.kill()
        else:
            os.killpg(process.pid, signal.SIGKILL)
    except (OSError, psutil.Error):
        pass
    await process.wait()


async def clone(url: str, target: Path) -> None:
    if not shutil.which("git"):
        raise ConsoleError("Git is not installed on the server.", 503, "git_not_found")
    kwargs = {"stdout": asyncio.subprocess.PIPE, "stderr": asyncio.subprocess.PIPE, "env": {**os.environ, "GIT_TERMINAL_PROMPT": "0"}}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    process = await asyncio.create_subprocess_exec(
        "git",
        "clone",
        "--depth",
        "1",
        "--",
        url,
        str(target),
        **kwargs,
    )
    try:
        output, errors = await asyncio.wait_for(process.communicate(), timeout=300)
    except asyncio.TimeoutError as err:
        await stop(process)
        shutil.rmtree(target, ignore_errors=True)
        raise ConsoleError("Git clone timed out after 300 seconds.", 504, "git_clone_timeout") from err
    if process.returncode == 0:
        return
    detail = errors.decode("utf-8", errors="replace").strip() or output.decode("utf-8", errors="replace").strip()
    shutil.rmtree(target, ignore_errors=True)
    raise ConsoleError(f"Git clone failed: {detail[-2000:]}", 400, "git_clone_failed")


async def prepare(
    settings: Settings,
    source: str,
    value: str = "",
    upload: Optional[UploadFile] = None,
) -> dict[str, object]:
    ident = str(uuid4())
    if source == "directory":
        root = allowed(Path(value), settings)
        return {"id": ident, "root": str(root), "source": {"type": source, "value": str(root)}, **choices(root), "created_at": stamp()}
    target = settings.projects / ident
    if source == "git":
        if not value.strip():
            raise ConsoleError("Git URL is required.")
        await clone(value.strip(), target)
        return {"id": ident, "root": str(target), "source": {"type": source, "value": value.strip()}, **choices(target), "created_at": stamp()}
    if source == "upload":
        if not upload or not upload.filename:
            raise ConsoleError("ZIP archive is required.")
        archive = settings.uploads / f"{ident}.zip"
        await copy_upload(upload, archive, settings.upload_limit)
        target.mkdir(parents=True, exist_ok=True)
        try:
            root = extract(archive, target, settings)
        except ConsoleError:
            shutil.rmtree(target, ignore_errors=True)
            raise
        except (zipfile.BadZipFile, OSError) as err:
            shutil.rmtree(target, ignore_errors=True)
            raise ConsoleError(f"Unable to extract ZIP: {err}", 400, "invalid_zip") from err
        return {"id": ident, "root": str(root), "source": {"type": source, "value": str(archive)}, **choices(root), "created_at": stamp()}
    raise ConsoleError("source must be git, upload, or directory")
