"""
REST endpoints exposing the NodeStore RPC for the entity table workbench.

Every route under /api/graph maps 1:1 onto (or is composed of) the RPC
methods defined in node_store.py:

    GET    /node/{id}                 -> getNode
    GET    /node/{id}/children        -> next
    POST   /node                      -> createNode(prevNodeId, data)
    PUT    /node/{id}                 -> updateNode
    POST   /entity/build              -> buildEntity(entity: str)
    POST   /entity/dump               -> dumpEntity(entity: Entity)
    POST   /link                      -> link(idFrom, idTo)
    DELETE /link/{edgeId}             -> unlink
    GET    /tree                      -> node tree below the root
    GET    /registry                  -> entity registry snapshot
    POST   /root                      -> set the startup rootId and reindex
    POST   /audit/{id}                -> audit (base class link/unlink)
    GET    /table/{id}                -> table model (columns + rows)
    PUT    /table/{id}/cell           -> update one cell
    POST   /table/{id}/rows           -> append a row
    POST   /table/{id}/save           -> persist the graph to disk
    GET    /table/{id}/export.csv     -> download the table as CSV
    POST   /table/{id}/import.csv     -> upload CSV, compare and update
"""

from typing import Optional

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

from node_store import EntityError, store

router = APIRouter(prefix="/api/graph", tags=["graph"])


class EntitySourceBody(BaseModel):
    entity: str


class EntityDumpBody(BaseModel):
    entity: dict


class CreateNodeBody(BaseModel):
    prevNodeId: str
    node: Optional[dict] = None


class UpdateNodeBody(BaseModel):
    node: dict


class LinkBody(BaseModel):
    idFrom: str
    idTo: str


class RootBody(BaseModel):
    rootId: str


class CellBody(BaseModel):
    rowNodeId: str
    column: str
    value: str


class RowBody(BaseModel):
    initial: Optional[dict[str, str]] = None


def _not_found(node_id: str) -> HTTPException:
    return HTTPException(status_code=404, detail=f"Node not found: {node_id}")


def _translate(exc: Exception) -> HTTPException:
    if isinstance(exc, KeyError):
        return _not_found(str(exc.args[0]) if exc.args else "?")
    if isinstance(exc, EntityError):
        return HTTPException(status_code=400, detail=str(exc))
    raise exc


# ----------------------------------------------------------------------
# RPC surface
# ----------------------------------------------------------------------
@router.get("/node/{node_id}")
async def get_node(node_id: str):
    try:
        return await store.get_node(node_id)
    except Exception as e:
        raise _translate(e)


@router.get("/node/{node_id}/children")
async def node_children(node_id: str):
    try:
        pairs = await store.next(node_id)
    except Exception as e:
        raise _translate(e)
    return [{"node": n, "edge": e} for n, e in pairs]


@router.post("/node")
async def create_node(body: CreateNodeBody):
    try:
        return await store.create_node(body.prevNodeId, body.node)
    except Exception as e:
        raise _translate(e)


@router.put("/node/{node_id}")
async def update_node(node_id: str, body: UpdateNodeBody):
    try:
        return await store.update_node(node_id, body.node)
    except Exception as e:
        raise _translate(e)


@router.post("/entity/build")
async def build_entity(body: EntitySourceBody):
    try:
        return await store.build_entity(body.entity)
    except Exception as e:
        raise _translate(e)


@router.post("/entity/dump")
async def dump_entity(body: EntityDumpBody):
    try:
        source = await store.dump_entity(body.entity)
        return {"source": source}
    except Exception as e:
        raise _translate(e)


@router.post("/link")
async def link(body: LinkBody):
    try:
        return await store.link(body.idFrom, body.idTo)
    except Exception as e:
        raise _translate(e)


@router.delete("/link/{edge_id}")
async def unlink(edge_id: str):
    try:
        await store.unlink(edge_id)
        return {"ok": True}
    except Exception as e:
        raise _translate(e)


# ----------------------------------------------------------------------
# Registry / tree / audit
# ----------------------------------------------------------------------
@router.get("/tree")
async def tree():
    return store.get_tree()


@router.get("/registry")
async def registry():
    return store.registry_snapshot()


@router.post("/root")
async def set_root(body: RootBody):
    if body.rootId not in (await _all_node_ids()):
        raise _not_found(body.rootId)
    info = await store.rebuild_index(body.rootId)
    await store.persist()
    return info


async def _all_node_ids():
    # Walk the whole graph from the current root so set_root can validate.
    seen: set[str] = set()

    async def walk(nid: str):
        if nid in seen:
            return
        seen.add(nid)
        for child_node, _edge in await store.next(nid):
            await walk(child_node["id"])

    await walk(store.root_id)
    return seen


@router.post("/audit/{node_id}")
async def audit_node(node_id: str):
    try:
        report = await store.audit_node(node_id)
        await store.persist()
        return report
    except Exception as e:
        raise _translate(e)


# ----------------------------------------------------------------------
# Table
# ----------------------------------------------------------------------
@router.get("/table/{node_id}")
async def get_table(node_id: str):
    try:
        return await store.get_table(node_id)
    except Exception as e:
        raise _translate(e)


@router.put("/table/{node_id}/cell")
async def update_cell(node_id: str, body: CellBody):
    try:
        result = await store.update_cell(node_id, body.rowNodeId, body.column, body.value)
        return {"ok": True, **result}
    except Exception as e:
        raise _translate(e)


@router.post("/table/{node_id}/rows")
async def create_row(node_id: str, body: Optional[RowBody] = None):
    try:
        initial = body.initial if body else None
        return await store.create_row(node_id, initial)
    except Exception as e:
        raise _translate(e)


@router.post("/table/{node_id}/save")
async def save_table(node_id: str):
    try:
        await store.get_table(node_id)  # validate the node is a table root
    except Exception as e:
        raise _translate(e)
    await store.persist()
    return {"ok": True}


@router.get("/table/{node_id}/export.csv")
async def export_csv(node_id: str):
    try:
        text = await store.export_csv(node_id)
        table = await store.get_table(node_id)
    except Exception as e:
        raise _translate(e)
    name = table["entityName"] or "table"
    return Response(
        content=text,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}.csv"'},
    )


@router.post("/table/{node_id}/import.csv")
async def import_csv(node_id: str, request: Request):
    body = (await request.body()).decode("utf-8-sig")
    try:
        report = await store.import_csv(node_id, body)
    except Exception as e:
        raise _translate(e)
    await store.persist()
    return report
