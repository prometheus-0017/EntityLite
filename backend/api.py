"""
Entity Language Workspace API - FastAPI REST server for file operations.

Provides HTTP endpoints for listing, reading, writing, creating, and deleting
.ent files in a configurable workspace directory.
"""

import os
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from node_api import router as graph_router
from node_store import store

WORKSPACE_DIR = Path(os.environ.get("ENTITY_WORKSPACE", "./workspace")).resolve()
# Startup rootId: every successor of this node carrying an entity is
# collected into the entity registry (see NodeStore.rebuild_index).
ROOT_NODE_ID = os.environ.get("ENTITY_ROOT_NODE", "root")

app = FastAPI(title="Entity Language Workspace API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class FileContent(BaseModel):
    content: str


class FileInfo(BaseModel):
    uri: str
    content: str
    name: str


def _safe_resolve(relative: str) -> Path:
    """Resolve a relative path within the workspace, preventing directory traversal."""
    target = (WORKSPACE_DIR / relative).resolve()
    if not str(target).startswith(str(WORKSPACE_DIR)):
        raise HTTPException(status_code=403, detail="Path traversal not allowed")
    return target


def _path_to_uri(path: Path) -> str:
    """Convert an absolute path to a canonical file URI (matches Monaco)."""
    p = str(path).replace(os.sep, "/").lstrip("/")
    if len(p) >= 2 and p[1] == ":":
        p = p[0].lower() + p[1:]
    return "file:///" + p.replace(":", "%3A")


@app.on_event("startup")
async def ensure_workspace():
    WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)
    store.initialize(root_id=ROOT_NODE_ID, persist_path=WORKSPACE_DIR / "graph.json")
    await store.load_or_seed()


app.include_router(graph_router)


@app.get("/api/files")
async def list_files():
    """List all .ent files in the workspace directory (relative paths)."""
    if not WORKSPACE_DIR.exists():
        return []
    files = []
    for f in sorted(WORKSPACE_DIR.rglob("*.ent")):
        if f.is_file():
            files.append(str(f.relative_to(WORKSPACE_DIR)))
    return files


@app.get("/api/files/{path:path}")
async def read_file(path: str):
    """Read a file's content."""
    target = _safe_resolve(path)
    if not target.exists():
        raise HTTPException(status_code=404, detail=f"File not found: {path}")
    if not target.is_file():
        raise HTTPException(status_code=400, detail=f"Not a file: {path}")
    content = target.read_text(encoding="utf-8")
    return FileInfo(
        uri=_path_to_uri(target),
        content=content,
        name=target.name,
    )


@app.put("/api/files/{path:path}")
async def write_file(path: str, body: FileContent):
    """Write content to an existing file."""
    target = _safe_resolve(path)
    if not target.exists():
        raise HTTPException(status_code=404, detail=f"File not found: {path}")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body.content, encoding="utf-8")
    return {"ok": True, "uri": _path_to_uri(target)}


@app.post("/api/files/{path:path}")
async def create_file(path: str, body: FileContent):
    """Create a new file."""
    target = _safe_resolve(path)
    if target.exists():
        raise HTTPException(status_code=409, detail=f"File already exists: {path}")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body.content, encoding="utf-8")
    return {"ok": True, "uri": _path_to_uri(target)}


@app.delete("/api/files/{path:path}")
async def delete_file(path: str):
    """Delete a file."""
    target = _safe_resolve(path)
    if not target.exists():
        raise HTTPException(status_code=404, detail=f"File not found: {path}")
    target.unlink()
    return {"ok": True}
