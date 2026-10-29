/**
 * API client for the entity graph workbench (backend /api/graph endpoints).
 * Mirrors the NodeStore RPC surface: getNode / next / buildEntity /
 * dumpEntity / createNode / updateNode / link / unlink, plus the table,
 * audit and CSV helpers built on top.
 */

export interface GraphNode {
  id: string
  extra: { entity?: string }
}

export interface GraphEdge {
  id: string
  from: string
  to: string
}

export interface EntityFieldInfo {
  name: string
  type: string
  hasValue: boolean
  value: string
}

export interface EntityClassInfo {
  name: string
  bases: string[]
  pk: string | null
  fields: EntityFieldInfo[]
}

export interface EntityInfo {
  raw: string
  classes: EntityClassInfo[]
  errors: unknown[]
}

export interface TableColumn {
  name: string
  type: string
  isPk: boolean
  hasValue: boolean
}

export interface TableCell {
  value: string
  overridden: boolean
}

export interface TableRow {
  nodeId: string
  edgeId: string
  className: string
  pkValue: string
  cells: Record<string, TableCell>
}

export interface TableModel {
  nodeId: string
  entityName: string
  columns: TableColumn[]
  rows: TableRow[]
}

export interface TreeNode {
  id: string
  missing?: boolean
  entityName: string | null
  hasEntity: boolean
  children: TreeNode[]
}

export interface AuditAction {
  action: 'link' | 'unlink' | 'keep'
  edgeId: string
  from: string
  base?: string
}

export interface AuditResult {
  ok: boolean
  nodeId: string
  className?: string
  bases?: string[]
  reason?: string
  errors?: unknown[]
  actions: AuditAction[]
  notes?: string[]
}

export interface CellChange {
  old: string
  new: string
}

export interface ImportReport {
  added: { nodeId: string; className: string; key: string }[]
  updated: { nodeId: string; key: string; changes: Record<string, CellChange> }[]
  unchanged: number
  missing: string[]
  unknownColumns: string[]
  skipped: number
}

async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, init)
  if (!res.ok) {
    let detail = res.statusText
    try {
      const body = await res.json()
      if (body?.detail) detail = typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail)
    } catch { /* keep statusText */ }
    throw new Error(detail)
  }
  return res.json() as Promise<T>
}

function jsonInit(method: string, body: unknown): RequestInit {
  return {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  }
}

// ---------------------------------------------------------------- RPC surface
export async function getNode(nodeId: string): Promise<GraphNode> {
  return request(`/api/graph/node/${encodeURIComponent(nodeId)}`)
}

export async function getNodeChildren(nodeId: string): Promise<{ node: GraphNode; edge: GraphEdge }[]> {
  return request(`/api/graph/node/${encodeURIComponent(nodeId)}/children`)
}

export async function createNode(prevNodeId: string, node: Partial<GraphNode> = {}): Promise<GraphNode> {
  return request('/api/graph/node', jsonInit('POST', { prevNodeId, node }))
}

export async function updateNode(nodeId: string, node: Partial<GraphNode>): Promise<GraphNode> {
  return request(`/api/graph/node/${encodeURIComponent(nodeId)}`, jsonInit('PUT', { node }))
}

export async function link(idFrom: string, idTo: string): Promise<GraphEdge> {
  return request('/api/graph/link', jsonInit('POST', { idFrom, idTo }))
}

export async function unlink(edgeId: string): Promise<{ ok: boolean }> {
  return request(`/api/graph/link/${encodeURIComponent(edgeId)}`, { method: 'DELETE' })
}

export async function buildEntity(entity: string): Promise<EntityInfo> {
  return request('/api/graph/entity/build', jsonInit('POST', { entity }))
}

export async function dumpEntity(entity: EntityInfo): Promise<string> {
  const res = await request<{ source: string }>('/api/graph/entity/dump', jsonInit('POST', { entity }))
  return res.source
}

// ------------------------------------------------------------ registry / audit
export async function getTree(): Promise<TreeNode> {
  return request('/api/graph/tree')
}

export async function auditNode(nodeId: string): Promise<AuditResult> {
  return request(`/api/graph/audit/${encodeURIComponent(nodeId)}`, { method: 'POST' })
}

// -------------------------------------------------------------------- table
export async function getTable(nodeId: string): Promise<TableModel> {
  return request(`/api/graph/table/${encodeURIComponent(nodeId)}`)
}

export async function updateCell(
  nodeId: string,
  rowNodeId: string,
  column: string,
  value: string,
): Promise<{ ok: boolean; rowNodeId: string; className: string; entity: string }> {
  return request(`/api/graph/table/${encodeURIComponent(nodeId)}/cell`, jsonInit('PUT', { rowNodeId, column, value }))
}

export async function createRow(
  nodeId: string,
  initial?: Record<string, string>,
): Promise<{ nodeId: string; className: string; entity: string }> {
  return request(`/api/graph/table/${encodeURIComponent(nodeId)}/rows`, jsonInit('POST', { initial: initial ?? null }))
}

export async function saveTable(nodeId: string): Promise<{ ok: boolean }> {
  return request(`/api/graph/table/${encodeURIComponent(nodeId)}/save`, { method: 'POST' })
}

export async function exportCsv(nodeId: string): Promise<string> {
  const res = await fetch(`/api/graph/table/${encodeURIComponent(nodeId)}/export.csv`)
  if (!res.ok) throw new Error(`Failed to export CSV: ${res.statusText}`)
  return res.text()
}

export async function importCsv(nodeId: string, content: string): Promise<ImportReport> {
  return request(`/api/graph/table/${encodeURIComponent(nodeId)}/import.csv`, {
    method: 'POST',
    headers: { 'Content-Type': 'text/csv; charset=utf-8' },
    body: content,
  })
}
