<template>
  <div class="node-editor">
    <div class="editor-toolbar">
      <span class="node-id" :title="nodeId">{{ nodeId }}</span>
      <span v-if="className" class="class-name">{{ className }}</span>
      <span v-if="parseErrors.length" class="parse-errors">{{ parseErrors.length }} 个解析问题</span>
      <div class="spacer"></div>
      <span v-if="dirty" class="dirty-dot" title="有未保存修改">●</span>
      <button class="edit-btn primary" :disabled="busy" @click="saveAndAudit">
        {{ busy ? '审计中…' : '完成并审计' }}
      </button>
    </div>
    <div ref="editorHost" class="monaco-host"></div>
    <div v-if="auditResult" :class="['audit-panel', { failed: !auditResult.ok }]">
      <div class="audit-header">
        <span>{{ auditResult.ok ? `审计通过:${auditResult.className}` : '审计未执行' }}</span>
        <button class="edit-btn" @click="auditResult = null">关闭</button>
      </div>
      <div v-if="!auditResult.ok && auditResult.reason" class="audit-line warn">{{ auditResult.reason }}</div>
      <div v-for="(note, i) in auditResult.notes || []" :key="'n' + i" class="audit-line">{{ note }}</div>
      <div v-for="action in auditResult.actions" :key="action.edgeId" class="audit-line">
        <template v-if="action.action === 'link'">
          <span class="badge link">已链接</span>
          基类 <b>{{ action.base }}</b> → 节点 {{ action.from }}
        </template>
        <template v-else-if="action.action === 'unlink'">
          <span class="badge unlink">已断开</span>
          移除了来自 {{ action.from }} 的旧边 {{ action.edgeId }}
        </template>
        <template v-else>
          <span class="badge keep">保持</span>
          已连接到基类节点 {{ action.from }}
        </template>
      </div>
      <div v-if="auditResult.errors?.length" class="audit-line warn">
        解析问题:{{ JSON.stringify(auditResult.errors) }}
      </div>
    </div>
    <div class="editor-footer">
      <span v-if="message">{{ message }}</span>
      <span v-else>Ctrl+I: 补全缺失字段 | F2: 重命名 | Ctrl+S: 保存并审计 | 语言: Python Entity</span>
    </div>
  </div>
</template>

<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import * as monaco from 'monaco-editor'
import { auditNode, buildEntity, getNode, updateNode } from '../../api/graphApi'
import { useMonacoLSP } from '../../composables/useMonacoLSP'
import type { AuditResult } from '../../api/graphApi'

const self = globalThis as any
self.MonacoEnvironment = {
  getWorker(_: string, _label: string) {
    return new Worker(new URL('monaco-editor/esm/vs/editor/editor.worker.js', import.meta.url), { type: 'module' })
  },
}

const props = defineProps<{
  nodeId: string
}>()

const emit = defineEmits<{
  (e: 'saved'): void
}>()

const editorHost = ref<HTMLDivElement>()
const className = ref('')
const parseErrors = ref<unknown[]>([])
const dirty = ref(false)
const busy = ref(false)
const message = ref('')
const error = ref('')
const auditResult = ref<AuditResult | null>(null)

const {
  registerCompletionProvider,
  registerCtrlI,
  registerF2,
  registerCtrlS,
  setupLSPSync,
  applyDiagnosticsToModel,
  subscribeDiagnostics,
} = useMonacoLSP()

let editor: monaco.editor.IStandaloneCodeEditor | null = null
let model: monaco.editor.ITextModel | null = null
let savedValue = ''
const versionMap = new Map<string, number>()
let lspSync: ReturnType<typeof setupLSPSync> | null = null

function getNodeUri(): string {
  return `node://graph/${props.nodeId}`
}

async function loadNode() {
  const node = await getNode(props.nodeId)
  const value = node.extra?.entity ?? ''
  savedValue = value
  dirty.value = false
  const uri = monaco.Uri.parse(getNodeUri())
  const existing = monaco.editor.getModel(uri)
  model = existing ?? monaco.editor.createModel(value, 'python', uri)
  if (existing) existing.setValue(value)
  model.setEOL(monaco.editor.EndOfLineSequence.LF)
  refreshParseInfo(value)
  if (!editor && editorHost.value) {
    editor = monaco.editor.create(editorHost.value, {
      model,
      theme: 'vs-dark',
      automaticLayout: true,
      tabSize: 4,
      insertSpaces: true,
      wordBasedSuggestions: 'off',
    })

    // Setup LSP document sync
    lspSync = setupLSPSync(editor, getNodeUri, versionMap)

    // Content change → LSP didChange + dirty tracking
    editor.onDidChangeModelContent(() => {
      const current = model?.getValue() ?? ''
      dirty.value = current !== savedValue
      lspSync?.sendDidChange()
    })

    // Handle diagnostics from LSP
    subscribeDiagnostics((uri, diagnostics) => {
      if (uri === getNodeUri() && model) {
        applyDiagnosticsToModel(model, diagnostics)
      }
    })

    // Register LSP features
    registerCompletionProvider()
    registerCtrlI(editor)
    registerF2(editor)
    registerCtrlS(editor, saveAndAudit)

    // Send didOpen to LSP
    lspSync.sendDidOpen()
  } else if (editor) {
    editor.setModel(model)
    lspSync = setupLSPSync(editor, getNodeUri, versionMap)
    lspSync.sendDidOpen()
  }
}

function refreshParseInfo(value: string) {
  parseErrors.value = []
  className.value = ''
  if (!value.trim()) return
  buildEntity(value)
    .then(info => {
      parseErrors.value = info.errors ?? []
      className.value = info.classes[0]?.name ?? ''
    })
    .catch(() => { /* keep previous state */ })
}

async function saveAndAudit() {
  if (!model || busy.value) return
  busy.value = true
  error.value = ''
  message.value = ''
  const value = model.getValue()
  try {
    await updateNode(props.nodeId, { id: props.nodeId, extra: { entity: value } })
    savedValue = value
    dirty.value = false
    refreshParseInfo(value)
    auditResult.value = await auditNode(props.nodeId)
    message.value = '已保存并完成审计'
    emit('saved')
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    busy.value = false
  }
}

onMounted(() => {
  loadNode().catch(err => {
    error.value = err instanceof Error ? err.message : String(err)
  })
})

onBeforeUnmount(() => {
  lspSync?.sendDidCloseAll()
  editor?.dispose()
  model?.dispose()
  editor = null
  model = null
})
</script>

<style scoped>
.node-editor {
  display: flex;
  flex-direction: column;
  height: 100%;
  overflow: hidden;
}

.editor-toolbar {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 12px;
  background: #2d2d2d;
  border-bottom: 1px solid #404040;
}

.node-id {
  color: #9cdcfe;
  font-size: 13px;
  max-width: 320px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.class-name {
  color: #dcdcaa;
  font-size: 13px;
  font-weight: 600;
}

.parse-errors {
  color: #f48771;
  font-size: 12px;
}

.spacer {
  flex: 1;
}

.dirty-dot {
  color: #d7ba7d;
}

.edit-btn {
  background: #3c3c3c;
  border: 1px solid #555;
  color: #ccc;
  border-radius: 3px;
  padding: 4px 14px;
  font-size: 12px;
  cursor: pointer;
}

.edit-btn:hover:not(:disabled) {
  background: #505050;
}

.edit-btn.primary {
  background: #007acc;
  border-color: #007acc;
  color: white;
}

.edit-btn.primary:hover:not(:disabled) {
  background: #0098ff;
}

.edit-btn:disabled {
  opacity: 0.5;
  cursor: default;
}

.monaco-host {
  flex: 1;
  min-height: 0;
}

.audit-panel {
  max-height: 220px;
  overflow: auto;
  background: #252526;
  border-top: 1px solid #404040;
  padding: 8px 12px;
  font-size: 12px;
  color: #bbb;
}

.audit-panel.failed {
  border-top-color: #f48771;
}

.audit-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  color: #e0e0e0;
  font-weight: 600;
  margin-bottom: 6px;
}

.audit-line {
  padding: 2px 0;
}

.audit-line.warn {
  color: #d7ba7d;
}

.badge {
  display: inline-block;
  font-size: 10px;
  font-weight: 700;
  border-radius: 2px;
  padding: 1px 5px;
  margin-right: 6px;
}

.badge.link {
  background: #237a46;
  color: #d7f5e2;
}

.badge.unlink {
  background: #7a2323;
  color: #f5d7d7;
}

.badge.keep {
  background: #3c3c3c;
  color: #bbb;
}

.editor-footer {
  padding: 4px 12px;
  background: #007acc;
  color: rgba(255, 255, 255, 0.85);
  font-size: 11px;
}
</style>
