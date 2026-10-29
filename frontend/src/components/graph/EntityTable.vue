<template>
  <div class="entity-table">
    <div class="table-toolbar">
      <span class="table-title">
        {{ model ? `${model.entityName} 表格` : '表格' }}
        <span class="table-sub">{{ model ? `${model.rows.length} 行` : '' }}</span>
      </span>
      <div class="table-actions">
        <button class="tbl-btn" :disabled="busy || !model" @click="addRow">+ 行</button>
        <button class="tbl-btn" :disabled="busy || !model" @click="downloadCsv">下载 CSV</button>
        <button class="tbl-btn" :disabled="busy || !model" @click="pickFile">上传 CSV</button>
        <button class="tbl-btn primary" :disabled="busy || !model" @click="save">保存</button>
        <input ref="fileInput" type="file" accept=".csv,text/csv" class="hidden-input" @change="onFileChosen" />
      </div>
    </div>
    <div class="table-hint">Tab: 右移 | Shift+Tab: 左移 | Enter: 下移(末行自动新建) | Esc: 取消 | 空值清除赋值</div>

    <div class="table-scroll">
      <table v-if="model && model.columns.length" class="grid">
        <thead>
          <tr>
            <th class="rownum">#</th>
            <th v-for="col in model.columns" :key="col.name" class="col-head">
              <span class="col-name">{{ col.name }}</span>
              <span v-if="col.isPk" class="pk-badge">PK</span>
              <span class="col-type">{{ col.type }}</span>
            </th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(row, ri) in model.rows" :key="row.nodeId">
            <td class="rownum" :title="`${row.className} (${row.nodeId})`">{{ ri + 1 }}</td>
            <td
              v-for="(col, ci) in model.columns"
              :key="col.name"
              :class="['cell', { editing: isEditing(ri, ci) }]"
              @click="beginEditAt(ri, ci)"
            >
              <input
                v-if="isEditing(ri, ci)"
                :ref="el => setCellRef(el, ri, ci)"
                v-model="editValue"
                class="cell-input"
                @keydown="onKeydown($event, ri, ci)"
                @blur="onBlur"
              />
              <span
                v-else
                :class="['cell-value', { inherited: !row.cells[col.name]?.overridden, pk: col.isPk }]"
              >{{ row.cells[col.name]?.value }}</span>
            </td>
          </tr>
          <tr v-if="!model.rows.length">
            <td class="no-rows" :colspan="model.columns.length + 1">暂无数据行,按 Enter 或点击「+ 行」新建</td>
          </tr>
        </tbody>
      </table>
      <div v-else-if="model" class="empty-state">当前节点实体没有可编辑字段</div>
      <div v-else-if="error" class="empty-state error">{{ error }}</div>
      <div v-else class="empty-state">加载中…</div>
    </div>

    <div v-if="report" class="report-panel">
      <div class="report-header">
        <span>CSV 导入结果:新增 {{ report.added.length }} | 更新 {{ report.updated.length }} | 未变化 {{ report.unchanged }} | 文件中缺失 {{ report.missing.length }}</span>
        <button class="tbl-btn" @click="report = null">关闭</button>
      </div>
      <div v-if="report.unknownColumns.length" class="report-line warn">忽略未知列:{{ report.unknownColumns.join(', ') }}</div>
      <div v-if="report.skipped" class="report-line warn">跳过无主键行:{{ report.skipped }}</div>
      <div v-for="u in report.updated" :key="u.nodeId" class="report-line">
        <b>{{ u.key }}</b>:
        <span v-for="(ch, col) in u.changes" :key="col" class="diff">{{ col }}: {{ ch.old }} → {{ ch.new }}</span>
      </div>
      <div v-for="a in report.added" :key="a.nodeId" class="report-line">
        <b>{{ a.key }}</b>: 新增行 {{ a.className }}
      </div>
      <div v-if="report.missing.length" class="report-line warn">表格中存在但文件缺失:{{ report.missing.join(', ') }}(未删除)</div>
    </div>

    <div class="table-status">
      <span v-if="message" class="status-msg">{{ message }}</span>
      <span v-else class="status-node">{{ nodeId }}</span>
      <span v-if="error" class="status-error">{{ error }}</span>
    </div>
  </div>
</template>

<script setup lang="ts">
import { nextTick, onMounted, ref } from 'vue'
import {
  createRow,
  exportCsv,
  getTable,
  importCsv,
  saveTable,
  updateCell,
} from '../../api/graphApi'
import type { ImportReport, TableModel } from '../../api/graphApi'

const props = defineProps<{
  nodeId: string
}>()

const emit = defineEmits<{
  (e: 'changed'): void
}>()

const model = ref<TableModel | null>(null)
const busy = ref(false)
const error = ref('')
const message = ref('')
const report = ref<ImportReport | null>(null)
const fileInput = ref<HTMLInputElement>()

interface CellPos { r: number; c: number }
const editing = ref<CellPos | null>(null)
const editValue = ref('')
const committing = ref(false)
const cellInputs = new Map<string, HTMLInputElement>()

function setCellRef(el: unknown, r: number, c: number) {
  if (el instanceof HTMLInputElement) cellInputs.set(`${r}:${c}`, el)
}

function isEditing(r: number, c: number): boolean {
  return !!editing.value && editing.value.r === r && editing.value.c === c
}

async function load() {
  error.value = ''
  try {
    model.value = await getTable(props.nodeId)
  } catch (err) {
    model.value = null
    error.value = err instanceof Error ? err.message : String(err)
  }
}

function cellKey(r: number, c: number): string {
  return `${r}:${c}`
}

function beginEditAt(r: number, c: number) {
  const m = model.value
  if (!m || r < 0 || c < 0 || r >= m.rows.length || c >= m.columns.length) return
  const col = m.columns[c]
  editing.value = { r, c }
  editValue.value = m.rows[r].cells[col.name]?.value ?? ''
  nextTick(() => {
    const el = cellInputs.get(cellKey(r, c))
    el?.focus()
    el?.select()
  })
}

async function commitEdit(target: CellPos | null) {
  const cur = editing.value
  if (!cur || committing.value) return
  committing.value = true
  const col = model.value?.columns[cur.c]
  const row = model.value?.rows[cur.r]
  const val = editValue.value
  editing.value = null
  try {
    if (col && row) {
      await updateCell(props.nodeId, row.nodeId, col.name, val)
      message.value = `已更新 ${row.className || '行'} . ${col.name}`
      await load()
      emit('changed')
    }
    if (target) {
      const m = model.value
      if (!m) return
      if (target.r >= m.rows.length) {
        // Cursor moved past the last row: create it, then edit its first cell.
        busy.value = true
        try {
          await createRow(props.nodeId)
          await load()
          emit('changed')
        } finally {
          busy.value = false
        }
        beginEditAt(Math.max((model.value?.rows.length ?? 1) - 1, 0), target.c)
      } else {
        beginEditAt(target.r, target.c)
      }
    }
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    committing.value = false
  }
}

function onBlur() {
  // Clicking away commits without moving the cursor.
  if (editing.value && !committing.value) void commitEdit(null)
}

function onKeydown(e: KeyboardEvent, r: number, c: number) {
  const cols = model.value?.columns.length ?? 0
  if (e.key === 'Tab') {
    e.preventDefault()
    if (e.shiftKey) {
      commitEdit(c > 0 ? { r, c: c - 1 } : r > 0 ? { r: r - 1, c: Math.max(cols - 1, 0) } : null)
    } else {
      commitEdit(c + 1 < cols ? { r, c: c + 1 } : { r: r + 1, c: 0 })
    }
  } else if (e.key === 'Enter') {
    e.preventDefault()
    commitEdit({ r: r + 1, c })
  } else if (e.key === 'Escape') {
    e.preventDefault()
    editing.value = null
  }
}

async function addRow() {
  busy.value = true
  error.value = ''
  try {
    await createRow(props.nodeId)
    await load()
    emit('changed')
    beginEditAt((model.value?.rows.length ?? 1) - 1, 0)
    message.value = '已新建行'
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    busy.value = false
  }
}

async function save() {
  busy.value = true
  error.value = ''
  try {
    await saveTable(props.nodeId)
    message.value = '已保存'
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    busy.value = false
  }
}

async function downloadCsv() {
  if (!model.value) return
  try {
    const text = await exportCsv(props.nodeId)
    // Prepend a BOM so Excel opens UTF-8 CSV correctly.
    const blob = new Blob(['\uFEFF' + text], { type: 'text/csv;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `${model.value.entityName || 'table'}.csv`
    a.click()
    URL.revokeObjectURL(url)
    message.value = '已导出 CSV'
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  }
}

function pickFile() {
  fileInput.value?.click()
}

async function onFileChosen(e: Event) {
  const input = e.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  busy.value = true
  error.value = ''
  try {
    const text = await file.text()
    report.value = await importCsv(props.nodeId, text)
    await load()
    emit('changed')
    message.value = 'CSV 导入完成'
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    busy.value = false
  }
}

onMounted(load)

defineExpose({ reload: load })
</script>

<style scoped>
.entity-table {
  display: flex;
  flex-direction: column;
  height: 100%;
  overflow: hidden;
}

.table-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 8px 12px;
  background: #2d2d2d;
  border-bottom: 1px solid #404040;
}

.table-title {
  color: #e0e0e0;
  font-size: 13px;
  font-weight: 600;
}

.table-sub {
  color: #888;
  font-weight: 400;
  margin-left: 8px;
  font-size: 12px;
}

.table-actions {
  display: flex;
  gap: 6px;
}

.hidden-input {
  display: none;
}

.tbl-btn {
  background: #3c3c3c;
  border: 1px solid #555;
  color: #ccc;
  border-radius: 3px;
  padding: 4px 12px;
  font-size: 12px;
  cursor: pointer;
}

.tbl-btn:hover:not(:disabled) {
  background: #505050;
}

.tbl-btn.primary {
  background: #007acc;
  border-color: #007acc;
  color: white;
}

.tbl-btn.primary:hover:not(:disabled) {
  background: #0098ff;
}

.tbl-btn:disabled {
  opacity: 0.5;
  cursor: default;
}

.table-hint {
  padding: 4px 12px;
  color: #777;
  font-size: 11px;
  background: #252526;
  border-bottom: 1px solid #333;
}

.table-scroll {
  flex: 1;
  overflow: auto;
  background: #1e1e1e;
}

.grid {
  border-collapse: collapse;
  min-width: 100%;
  font-size: 13px;
}

.grid th {
  position: sticky;
  top: 0;
  background: #252526;
  border: 1px solid #404040;
  padding: 6px 10px;
  text-align: left;
  color: #cccccc;
  white-space: nowrap;
  z-index: 1;
}

.col-name {
  font-weight: 600;
  margin-right: 6px;
}

.col-type {
  color: #6a9955;
  font-size: 11px;
  margin-left: 6px;
}

.pk-badge {
  background: #b58900;
  color: #1e1e1e;
  font-size: 9px;
  font-weight: 700;
  border-radius: 2px;
  padding: 1px 4px;
  vertical-align: middle;
}

.rownum {
  background: #252526;
  color: #777;
  border: 1px solid #404040;
  padding: 4px 8px;
  text-align: right;
  min-width: 36px;
  font-size: 12px;
}

.grid td.cell {
  border: 1px solid #404040;
  padding: 4px 10px;
  min-width: 90px;
  cursor: cell;
  color: #d4d4d4;
}

.grid td.cell:hover {
  background: #2a2d2e;
}

.grid td.cell.editing {
  padding: 0;
  background: #1e1e1e;
  outline: 1px solid #007acc;
}

.cell-value.inherited {
  color: #666;
  font-style: italic;
}

.cell-value.pk {
  color: #dcdcaa;
}

.cell-input {
  width: 100%;
  height: 100%;
  box-sizing: border-box;
  background: #1e1e1e;
  border: none;
  outline: none;
  color: #d4d4d4;
  font-size: 13px;
  padding: 4px 10px;
  font-family: inherit;
}

.no-rows {
  color: #777;
  text-align: center;
  padding: 16px;
}

.empty-state {
  padding: 40px;
  text-align: center;
  color: #888;
}

.empty-state.error {
  color: #f48771;
}

.report-panel {
  max-height: 200px;
  overflow: auto;
  background: #252526;
  border-top: 1px solid #404040;
  padding: 8px 12px;
  font-size: 12px;
  color: #bbb;
}

.report-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  color: #e0e0e0;
  font-weight: 600;
  margin-bottom: 6px;
}

.report-line {
  padding: 1px 0;
}

.report-line.warn {
  color: #d7ba7d;
}

.report-line .diff {
  margin-right: 10px;
}

.report-line .diff::before {
  content: '• ';
  color: #666;
}

.table-status {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 4px 12px;
  background: #007acc;
  color: white;
  font-size: 12px;
  min-height: 22px;
}

.status-msg {
  color: #ffffff;
}

.status-node {
  color: rgba(255, 255, 255, 0.75);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.status-error {
  color: #ffd7d7;
}
</style>
