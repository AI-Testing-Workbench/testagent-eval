from __future__ import annotations

import asyncio
import json
import os
import tempfile
from functools import partial
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any


class ConsoleError(Exception):
    def __init__(self, message: str, status: int = 400, code: str = "invalid_request"):
        super().__init__(message)
        self.status = status
        self.code = code


def stamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


async def run_in_thread(func, *args, **kwargs):
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(None, partial(func, *args, **kwargs))


def unlink(path: Path) -> None:
    if path.exists():
        path.unlink()


def relative(value: str, name: str) -> Path:
    text = value.strip().replace("\\", "/")
    path = PurePosixPath(text)
    if not text or path.is_absolute() or any(item in {"", ".", ".."} for item in path.parts):
        raise ConsoleError(f"{name} must be a non-empty relative path")
    if path.parts and ":" in path.parts[0]:
        raise ConsoleError(f"{name} must be a relative path")
    return Path(*path.parts)


def inside(root: Path, value: Path, name: str) -> Path:
    base = root.resolve()
    target = value.resolve(strict=False)
    try:
        target.relative_to(base)
    except ValueError as err:
        raise ConsoleError(f"{name} must stay inside its project root") from err
    return target


def child(root: Path, value: str, name: str) -> Path:
    return inside(root, root / relative(value, name), name)


def json_write(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(value, ensure_ascii=False, indent=2) + "\n"
    handle = tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False)
    try:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
        handle.close()
        os.replace(handle.name, path)
    except BaseException:
        handle.close()
        unlink(Path(handle.name))
        raise


def text_write(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False)
    try:
        handle.write(value)
        handle.flush()
        os.fsync(handle.fileno())
        handle.close()
        os.replace(handle.name, path)
    except BaseException:
        handle.close()
        unlink(Path(handle.name))
        raise


def tail(path: Path, limit: int = 20000) -> str:
    if not path.is_file():
        return ""
    with path.open("rb") as file:
        file.seek(0, os.SEEK_END)
        size = file.tell()
        file.seek(max(0, size - limit))
        return file.read().decode("utf-8", errors="replace")


def public(item: dict[str, Any]) -> dict[str, Any]:
    value = dict(item)
    value.pop("root", None)
    value.pop("source_value", None)
    return value
