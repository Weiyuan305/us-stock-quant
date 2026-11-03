from __future__ import annotations

import os
import stat
from pathlib import Path, PurePosixPath

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse

_MAX_BYTES = 128 * 1024 * 1024
_MAX_MEMBERS = 10_000


def validate_frontend_dist(root: Path) -> Path:
    if not isinstance(root, Path) or not root.is_absolute():
        raise ValueError("frontend build root is invalid")
    try:
        metadata = root.lstat()
    except OSError:
        raise ValueError("frontend build root is invalid") from None
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
        raise ValueError("frontend build root is invalid")
    total = 0
    members = 0
    for current, directories, files in os.walk(root, topdown=True, followlinks=False):
        current_path = Path(current)
        current_metadata = current_path.lstat()
        if stat.S_ISLNK(current_metadata.st_mode) or not stat.S_ISDIR(current_metadata.st_mode):
            raise ValueError("frontend build member is invalid")
        for name in directories:
            item = (current_path / name).lstat()
            if stat.S_ISLNK(item.st_mode) or not stat.S_ISDIR(item.st_mode):
                raise ValueError("frontend build member is invalid")
        for name in files:
            item = (current_path / name).lstat()
            if stat.S_ISLNK(item.st_mode) or not stat.S_ISREG(item.st_mode) or item.st_nlink != 1:
                raise ValueError("frontend build member is invalid")
            members += 1
            total += item.st_size
            if members > _MAX_MEMBERS or total > _MAX_BYTES:
                raise ValueError("frontend build exceeds fixed bounds")
    index = root / "index.html"
    if not index.is_file():
        raise ValueError("frontend build root is invalid")
    return root


def mount_static_frontend(app: FastAPI, root: Path) -> None:
    dist = validate_frontend_dist(root)

    @app.get("/{frontend_path:path}", include_in_schema=False)
    def frontend(frontend_path: str):  # type: ignore[no-untyped-def]
        if frontend_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Not Found")
        relative = PurePosixPath(frontend_path)
        if relative.is_absolute() or ".." in relative.parts:
            raise HTTPException(status_code=404, detail="Not Found")
        target = dist.joinpath(*relative.parts) if frontend_path else dist / "index.html"
        if target.is_file() and not target.is_symlink():
            return FileResponse(target)
        if frontend_path.startswith("assets/") or relative.suffix:
            raise HTTPException(status_code=404, detail="Not Found")
        index = (dist / "index.html").read_text(encoding="utf-8")
        return HTMLResponse(index.replace("<head>", '<head><base href="/">', 1))


__all__ = ["mount_static_frontend", "validate_frontend_dist"]
