/**
 * API client for the entity graph workbench.
 *
 * All calls go through the WebSocket JSON-RPC channel (same as LSP),
 * using the RPC interface the user specified:
 *   getNode / next / buildEntity / dumpEntity /
 *   createNode / updateNode / link / unlink
 * plus the extended table / audit / CSV helpers.
 */

import { useLSP } from '../composables/useLSP'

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

function rpc() {
  return useLSP().sendRequest
}

function rpcError(err: any): Error {
  const msg = typeof err === 'string' ? err : (err?.message ?? JSON.stringify(err))
  return new Error(msg)
}

// ---------------------------------------------------------------- RPC surface
export async function getNode(nodeId: string): Promise<GraphNode> {
  return rpc()('getNode', { nodeId }).catch(rpcError)
}

export async function getNodeChildren(nodeId: string): Promise<{ node: GraphNode; edge: GraphEdge }[]> {
  return rpc()('next', { nodeId }).catch(rpcError)
}

export async function createNode(prevNodeId: string, node: Partial<GraphNode> = {}): Promise<GraphNode> {
  return rpc()('createNode', { prevNodeId, node }).catch(rpcError)
}

export async function updateNode(nodeId: string, node: Partial<GraphNode>): Promise<GraphNode> {
  return rpc()('updateNode', { nodeId, node }).catch(rpcError)
}

export async function link(idFrom: string, idTo: string): Promise<GraphEdge> {
  return rpc()('link', { idFrom, idTo }).catch(rpcError)
}

export async function unlink(edgeId: string): Promise<{ ok: boolean }> {
  return rpc()('unlink', { edgeId }).catch(rpcError)
}

export async function buildEntity(entity: string): Promise<EntityInfo> {
  return rpc()('buildEntity', { entity }).catch(rpcError)
}

export async function dumpEntity(entity: EntityInfo): Promise<string> {
  const res = await rpc()('dumpEntity', { entity }).catch(rpcError)
  return res.source
}

// ------------------------------------------------------------ registry / audit
export async function getTree(): Promise<TreeNode> {
  return rpc()('getTree', {}).catch(rpcError)
}

export async function getRegistry(): Promise<Record<string, string>> {
  return rpc()('getRegistry', {}).catch(rpcError)
}

export async function setRoot(rootId: string): Promise<{ rootId: string; indexed: number }> {
  return rpc()('setRoot', { rootId }).catch(rpcError)
}

export async function auditNode(nodeId: string): Promise<AuditResult> {
  return rpc()('audit', { nodeId }).catch(rpcError)
}

// -------------------------------------------------------------------- table
export async function getTable(nodeId: string): Promise<TableModel> {
  return rpc()('getTable', { nodeId }).catch(rpcError)
}

export async function updateCell(
  nodeId: string,
  rowNodeId: string,
  column: string,
  value: string,
): Promise<{ ok: boolean; rowNodeId: string; className: string; entity: string }> {
  return rpc()('updateCell', { nodeId, rowNodeId, column, value }).catch(rpcError)
}

export async function createRow(
  nodeId: string,
  initial?: Record<string, string>,
): Promise<{ nodeId: string; className: string; entity: string }> {
  return rpc()('createRow', { nodeId, initial: initial ?? null }).catch(rpcError)
}

export async function saveTable(nodeId: string): Promise<{ ok: boolean }> {
  return rpc()('saveTable', { nodeId }).catch(rpcError)
}

export async function exportCsv(nodeId: string): Promise<string> {
  const res = await rpc()('exportCsv', { nodeId }).catch(rpcError)
  return res.csv
}

export async function importCsv(nodeId: string, content: string): Promise<ImportReport> {
  return rpc()('importCsv', { nodeId, content }).catch(rpcError)
}
