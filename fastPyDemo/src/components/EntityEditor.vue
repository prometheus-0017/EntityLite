<template>
  <div class="entity-editor-wrapper">
    <div class="toolbar">
      <span class="title">Entity Editor</span>
      <span class="hint">Ctrl+I: 补全缺失字段 | F2: 重命名 | 语言: Python Entity</span>
    </div>
    <div ref="editorContainer" class="editor-container"></div>

    <!-- Rename Dialog -->
    <div v-if="renameDialogVisible" class="rename-dialog" :style="{ top: renameDialogTop, left: renameDialogLeft }">
      <div class="rename-header">重命名 {{ renameSymbolType === 'class' ? '类' : '属性' }}</div>
      <div class="rename-body">
        <div class="rename-row">
          <label>原名</label>
          <span class="rename-old">{{ renameOldName }}</span>
        </div>
        <div class="rename-row">
          <label>新名</label>
          <input ref="renameInputRef" v-model="renameNewName" class="rename-input"
                 @keydown.enter="confirmRename" @keydown.escape="cancelRename" />
        </div>
        <div v-if="renameHasBases" class="rename-row rename-check">
          <label><input type="checkbox" v-model="renameBases" /> 同时重命名基类中的同名属性</label>
        </div>
        <div v-if="renameHasDerived" class="rename-row rename-check">
          <label><input type="checkbox" v-model="renameDerived" /> 同时重命名派生类中的同名属性</label>
        </div>
      </div>
      <div class="rename-footer">
        <button @click="confirmRename" class="rename-btn rename-ok">确定</button>
        <button @click="cancelRename" class="rename-btn rename-cancel">取消</button>
      </div>
    </div>

    <div class="status-bar">
      <span :class="['status-indicator', connected ? 'connected' : 'disconnected']">
        {{ connected ? 'LSP Connected' : 'Disconnected' }}
      </span>
      <span class="cursor-pos">Ln {{ cursorLine }}, Col {{ cursorCol }}</span>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, onMounted, onBeforeUnmount } from 'vue'
import * as monaco from 'monaco-editor'

// Configure Monaco worker for Vite
self.MonacoEnvironment = {
  getWorker(_: string, _label: string) {
    return new Worker(new URL('monaco-editor/esm/vs/editor/editor.worker.js', import.meta.url), { type: 'module' })
  },
}

const editorContainer = ref<HTMLDivElement>()
const connected = ref(false)
const cursorLine = ref(1)
const cursorCol = ref(1)

// Rename dialog state
const renameDialogVisible = ref(false)
const renameDialogTop = ref('0px')
const renameDialogLeft = ref('0px')
const renameSymbolType = ref<'class' | 'field'>('field')
const renameOldName = ref('')
const renameNewName = ref('')
const renameClassName = ref('')
const renameBases = ref(false)
const renameDerived = ref(false)
const renameHasBases = ref(false)
const renameHasDerived = ref(false)
const renameInputRef = ref<HTMLInputElement>()

let editor: monaco.editor.IStandaloneCodeEditor | null = null
let ws: WebSocket | null = null
let requestId = 1
let pendingRequests: Map<number, { resolve: (v: any) => void; reject: (e: any) => void }> = new Map()
let documentUri = 'file:///entity-editor/main.py'
let reconnectTimer: ReturnType<typeof setTimeout> | null = null

// Default example content
const defaultContent = `# Entity Editor - Python Entity DSL
# Built-in types: union, Union, null, Optional, optional

class Person:
    name: str
    age: int
    gender: union['f', 'm']

class Employee(Person):
    employee_id: str
    department: str

class Jenny(Person):
    gender = 'f'
    age = 12
    name = 'Jenny'
`

// ============ JSON-RPC over WebSocket ============

function connectLSP() {
  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  const wsUrl = `${protocol}//${window.location.host}/lsp`

  try {
    ws = new WebSocket(wsUrl)

    ws.onopen = () => {
      connected.value = true
      console.log('[EntityEditor] LSP WebSocket connected')
      // Send initialize request
      sendRequest('initialize', {
        processId: null,
        capabilities: {
          textDocument: {
            synchronization: { dynamicRegistration: false },
            completion: { dynamicRegistration: false },
            publishDiagnostics: { relatedInformation: true },
          },
        },
        rootUri: null,
        workspaceFolders: null,
      }).then(() => {
        // Send initialized notification
        sendNotification('initialized', {})
        // Open the document
        sendNotification('textDocument/didOpen', {
          textDocument: {
            uri: documentUri,
            languageId: 'python',
            version: 1,
            text: editor?.getValue() || defaultContent,
          },
        })
      })
    }

    ws.onmessage = (event) => {
      const msg = JSON.parse(event.data)
      console.log('[EntityEditor] LSP recv:', msg.method || `response#${msg.id}`, msg)
      handleMessage(msg)
    }

    ws.onclose = () => {
      connected.value = false
      scheduleReconnect()
    }

    ws.onerror = () => {
      connected.value = false
    }
  } catch {
    scheduleReconnect()
  }
}

function scheduleReconnect() {
  if (reconnectTimer) clearTimeout(reconnectTimer)
  reconnectTimer = setTimeout(connectLSP, 3000)
}

function sendRequest(method: string, params: any): Promise<any> {
  return new Promise((resolve, reject) => {
    const id = requestId++
    pendingRequests.set(id, { resolve, reject })
    const msg = JSON.stringify({ jsonrpc: '2.0', id, method, params })
    console.log('[EntityEditor] LSP send:', method, 'id:', id)
    ws?.send(msg)
  })
}

function sendNotification(method: string, params: any) {
  ws?.send(JSON.stringify({
    jsonrpc: '2.0',
    method,
    params,
  }))
}

function handleMessage(msg: any) {
  // Response to a request
  if (msg.id !== undefined && pendingRequests.has(msg.id)) {
    const pending = pendingRequests.get(msg.id)!
    pendingRequests.delete(msg.id)
    if (msg.error) {
      pending.reject(msg.error)
    } else {
      pending.resolve(msg.result)
    }
    return
  }

  // Server notification
  if (msg.method === 'textDocument/publishDiagnostics') {
    applyDiagnostics(msg.params)
  }
}

// ============ Diagnostics ============

const diagnosticDecorations: monaco.editor.IModelDeltaDecoration[] = []
let diagnosticMarkerOwner = 'entity-validator'

function applyDiagnostics(params: any) {
  const model = editor?.getModel()
  if (!model) return

  const markers: monaco.editor.IMarkerData[] = []
  for (const d of params.diagnostics) {
    markers.push({
      severity: mapSeverity(d.severity),
      message: d.message,
      startLineNumber: d.range.start.line + 1,
      startColumn: d.range.start.character + 1,
      endLineNumber: d.range.end.line + 1,
      endColumn: Math.max(d.range.end.character + 1, d.range.start.character + 2),
      source: d.source || 'entity-validator',
    })
  }

  monaco.editor.setModelMarkers(model, diagnosticMarkerOwner, markers)
}

/**
 * 映射 LSP 严重性到 Monaco 严重性
 * @param sev 
 */
function mapSeverity(sev: number): monaco.MarkerSeverity {
  switch (sev) {
    case 1: return monaco.MarkerSeverity.Error
    case 2: return monaco.MarkerSeverity.Warning
    case 3: return monaco.MarkerSeverity.Info
    case 4: return monaco.MarkerSeverity.Hint
    default: return monaco.MarkerSeverity.Error
  }
}

// ============ Completion Provider ============

function registerCompletionProvider() {
  monaco.languages.registerCompletionItemProvider('python', {
    triggerCharacters: ['.', '[', '(', '=', "'", '"', ','],
    provideCompletionItems: async (model, position) => {
      console.log('[EntityEditor] Completion triggered, connected:', connected.value, 'pos:', position.lineNumber, position.column)

      if (!connected.value || !ws) {
        console.warn('[EntityEditor] Completion: not connected')
        return { suggestions: [] }
      }

      try {
        const result = await sendRequest('textDocument/completion', {
          textDocument: { uri: documentUri },
          position: { line: position.lineNumber - 1, character: position.column - 1 },
        })

        console.log('[EntityEditor] Completion result:', result)

        if (!result) return { suggestions: [] }

        const items = result.items || []
        return {
          suggestions: items.map((item: any) => {
            let range = getWordRangeAtPosition(model, position)
            // For union value completion, calculate range from after '=' to end of line
            if (item.data === 'union_value') {
              const line = model.getLineContent(position.lineNumber)
              const eqMatch = line.match(/^(\s*\w+\s*=\s*)/)
              if (eqMatch) {
                const afterEqCol = eqMatch[1].length + 1  // 1-based
                // Skip opening quote if present
                const afterEq = line.substring(eqMatch[1].length)
                const startCol = (afterEq.startsWith("'") || afterEq.startsWith('"')) ? afterEqCol + 1 : afterEqCol
                range = {
                  startLineNumber: position.lineNumber,
                  startColumn: startCol,
                  endLineNumber: position.lineNumber,
                  endColumn: line.length + 1,
                }
              }
            }
            // For pk value completion, replace from after the last '=', '[' or ','
            // (plus an optional opening quote) up to the cursor, so list values
            // like `students = ['E0` keep their prefix and closing bracket
            if (item.data === 'pk_value') {
              const line = model.getLineContent(position.lineNumber)
              const before = line.substring(0, position.column - 1)
              const delimMatch = before.match(/^(.*[=\[,]\s*['"]?)/)
              if (delimMatch) {
                // Consume an auto-closed quote right after the cursor, since
                // the insert text carries its own closing quote
                const charAfter = line.charAt(position.column - 1)
                const endColumn = (charAfter === "'" || charAfter === '"') ? position.column + 1 : position.column
                range = {
                  startLineNumber: position.lineNumber,
                  startColumn: delimMatch[1].length + 1,
                  endLineNumber: position.lineNumber,
                  endColumn,
                }
              }
            }
            return {
              label: item.label,
              kind: mapCompletionKind(item.kind),
              insertText: item.insertText || item.label,
              detail: item.detail || '',
              range,
            }
          }),
        }
      } catch (err) {
        console.error('[EntityEditor] Completion error:', err)
        return { suggestions: [] }
      }
    },
  })
}

function mapCompletionKind(kind: number): monaco.languages.CompletionItemKind {
  const K = monaco.languages.CompletionItemKind
  switch (kind) {
    case 1: return K.Text
    case 2: return K.Method
    case 3: return K.Function
    case 5: return K.Field
    case 6: return K.Variable
    case 7: return K.Class
    case 14: return K.Keyword
    case 25: return K.TypeParameter
    default: return K.Text
  }
}

function getWordRangeAtPosition(model: monaco.editor.ITextModel, position: monaco.Position): monaco.IRange {
  const word = model.getWordUntilPosition(position)
  return {
    startLineNumber: position.lineNumber,
    startColumn: word.startColumn,
    endLineNumber: position.lineNumber,
    endColumn: word.endColumn,
  }
}

// ============ Ctrl+I: Complete Missing Fields ============

function registerCtrlI() {
  if (!editor) return

  // Use addCommand for reliable keybinding (overrides built-in)
  editor.addCommand(monaco.KeyMod.CtrlCmd | monaco.KeyCode.KeyI, async () => {
    if (!editor || !connected.value) {
      console.warn('[EntityEditor] Ctrl+I: not connected to LSP')
      return
    }

    const position = editor.getPosition()
    if (!position) return

    const model = editor.getModel()
    if (!model) return

    const lineContent = model.getLineContent(position.lineNumber)
    const classMatch = lineContent.match(/^\s*class\s+(\w+)/)

    console.log('[EntityEditor] Ctrl+I pressed, line:', position.lineNumber, 'content:', lineContent, 'match:', classMatch)

    if (!classMatch) {
      console.log('[EntityEditor] Cursor is not on a class declaration line')
      return
    }

    try {
      const result = await sendRequest('entity/completeFields', {
        textDocument: { uri: documentUri },
        position: { line: position.lineNumber - 1, character: position.column - 1 },
      })

      console.log('[EntityEditor] completeFields result:', result)

      if (result && result.fields && result.fields.length > 0) {
        insertMissingFields(editor, position, result.fields)
      } else {
        console.log('[EntityEditor] No missing fields to complete')
      }
    } catch (err) {
      console.error('[EntityEditor] Failed to complete fields:', err)
    }
  })
}

function insertMissingFields(
  ed: monaco.editor.IStandaloneCodeEditor,
  classPos: monaco.Position,
  fields: Array<{ name: string; type: string; line: number; has_value?: boolean; value_repr?: string }>
) {
  const model = ed.getModel()
  if (!model) return

  // Find the class body start position
  // Look for the line after the class declaration
  let insertLine = classPos.lineNumber + 1
  let indent = '    '

  // Check if there's already content in the class body
  const classLine = model.getLineContent(classPos.lineNumber)
  const classIndent = classLine.match(/^(\s*)/)?.[1] || ''
  indent = classIndent + '    '

  // Find the first non-empty line in the class body to determine insertion point
  let lastFieldLine = classPos.lineNumber
  let lineNum = classPos.lineNumber + 1
  while (lineNum <= model.getLineCount()) {
    const line = model.getLineContent(lineNum)
    const trimmed = line.trim()
    if (trimmed === '' || trimmed.startsWith('#')) {
      lineNum++
      continue
    }
    // Check if this line is still inside the class (indented more than class declaration)
    const lineIndent = line.match(/^(\s*)/)?.[1] || ''
    if (lineIndent.length > classIndent.length) {
      lastFieldLine = lineNum
      lineNum++
    } else {
      break
    }
  }

  // Build the text to insert
  const insertions = fields.map(f => {
    if (f.has_value && f.value_repr) {
      // Base class has an assigned value, carry it over without type annotation
      return `${indent}${f.name} = ${f.value_repr}`
    }
    // No value assigned, just field name without type annotation
    return `${indent}${f.name}`
  })
  const insertText = insertions.join('\n') + '\n'

  // Insert after the last field line
  const insertPos = new monaco.Position(lastFieldLine + 1, 1)
  ed.executeEdits('complete-fields', [{
    range: new monaco.Range(insertPos.lineNumber, 1, insertPos.lineNumber, 1),
    text: insertText,
    forceMoveMarkers: true,
  }])
}

// ============ F2: Rename Refactoring ============

function registerF2() {
  if (!editor) return
  editor.addCommand(monaco.KeyCode.F2, async () => {
    if (!editor || !connected.value) return

    const position = editor.getPosition()
    if (!position) return
    const model = editor.getModel()
    if (!model) return

    const lineContent = model.getLineContent(position.lineNumber)
    const wordAtCursor = model.getWordAtPosition(position)
    if (!wordAtCursor) return

    const word = wordAtCursor.word
    const classMatch = lineContent.match(/^\s*class\s+(\w+)/)

    // Determine symbol type
    let symbolType: 'class' | 'field' = 'field'
    let className = ''
    let hasBases = false
    let hasDerived = false

    if (classMatch && classMatch[1] === word) {
      // Cursor is on a class name in a class declaration
      symbolType = 'class'
      className = word
    } else {
      // Check if inside a class body
      const classDeclMatch = lineContent.match(/^\s*class\s+(\w+)/)
      if (classDeclMatch) {
        // On class declaration line but not on the class name itself
        return
      }
      // Walk up to find the enclosing class
      for (let i = position.lineNumber - 1; i >= 1; i--) {
        const l = model.getLineContent(i)
        const m = l.match(/^\s*class\s+(\w+)/)
        if (m) {
          className = m[1]
          break
        }
      }
      if (!className) return
      symbolType = 'field'
    }

    // Query backend for base/derived info
    try {
      const info = await sendRequest('entity/renameInfo', {
        textDocument: { uri: documentUri },
        className,
        symbolType,
        symbolName: word,
      })
      hasBases = info?.hasBases ?? false
      hasDerived = info?.hasDerived ?? false
    } catch {
      // If renameInfo not available, show without scope options
    }

    // Position dialog near cursor
    const editorRect = editor.getDomNode()?.getBoundingClientRect()
    const cursorCoords = editor.getScrolledVisiblePosition(position)
    if (editorRect && cursorCoords) {
      renameDialogTop.value = `${cursorCoords.top + 30}px`
      renameDialogLeft.value = `${cursorCoords.left + 20}px`
    }

    renameSymbolType.value = symbolType
    renameOldName.value = word
    renameNewName.value = word
    renameClassName.value = className
    renameBases.value = false
    renameDerived.value = false
    renameHasBases.value = hasBases
    renameHasDerived.value = hasDerived
    renameDialogVisible.value = true

    // Focus input and select all text after dialog renders
    setTimeout(() => {
      renameInputRef.value?.focus()
      renameInputRef.value?.select()
    }, 50)
  })
}

async function confirmRename() {
  const newName = renameNewName.value.trim()
  if (!newName || newName === renameOldName.value) {
    renameDialogVisible.value = false
    return
  }

  try {
    const result = await sendRequest('entity/rename', {
      textDocument: { uri: documentUri },
      symbolType: renameSymbolType.value,
      oldName: renameOldName.value,
      newName,
      className: renameClassName.value,
      renameBases: renameBases.value,
      renameDerived: renameDerived.value,
    })

    if (result?.edits && result.edits.length > 0 && editor) {
      const model = editor.getModel()
      if (!model) return

      // Sort edits in reverse order (bottom-right to top-left) to preserve positions
      const sorted = [...result.edits].sort((a: any, b: any) => {
        if (a.line !== b.line) return b.line - a.line
        return b.col - a.col
      })

      const monacoEdits: monaco.editor.IIdentifiedSingleEditOperation[] = sorted.map((e: any) => ({
        range: new monaco.Range(e.line + 1, e.col + 1, e.line + 1, e.col + 1 + e.length),
        text: newName,
        forceMoveMarkers: false,
      }))

      editor.executeEdits('rename', monacoEdits)
    }
  } catch (err) {
    console.error('[EntityEditor] Rename failed:', err)
  }

  renameDialogVisible.value = false
}

function cancelRename() {
  renameDialogVisible.value = false
}

// ============ Save / Load (stub) ============

/** Save content string — stub, will be replaced with real persistence later. */
function save(content: string): void {
  console.log('[EntityEditor] save(stub):', content.length, 'chars')
}

/** Load content string — stub, will be replaced with real persistence later. */
function load(): string {
  console.log('[EntityEditor] load(stub)')
  return ''
}

defineExpose({ save, load })

// ============ Editor Setup ============

function initEditor() {
  if (!editorContainer.value) return

  editor = monaco.editor.create(editorContainer.value, {
    value: defaultContent,
    language: 'python',
    theme: 'vs-dark',
    automaticLayout: true,
    fontSize: 14,
    minimap: { enabled: false },
    scrollBeyondLastLine: false,
    renderWhitespace: 'selection',
    tabSize: 4,
    insertSpaces: true,
    wordBasedSuggestions: 'off',
  })

  // Track cursor position
  editor.onDidChangeCursorPosition((e) => {
    cursorLine.value = e.position.lineNumber
    cursorCol.value = e.position.column
  })

  // Send changes to LSP
  let version = 1
  editor.onDidChangeModelContent(() => {
    version++
    sendNotification('textDocument/didChange', {
      textDocument: {
        uri: documentUri,
        version,
      },
      contentChanges: [{ text: editor?.getValue() || '' }],
    })
  })

  registerCompletionProvider()
  registerCtrlI()
  registerF2()
}

onMounted(() => {
  initEditor()
  connectLSP()
})

onBeforeUnmount(() => {
  if (reconnectTimer) clearTimeout(reconnectTimer)
  sendNotification('textDocument/didClose', {
    textDocument: { uri: documentUri },
  })
  ws?.close()
  editor?.dispose()
})
</script>

<style scoped>
.entity-editor-wrapper {
  display: flex;
  flex-direction: column;
  height: 100vh;
  width: 100vw;
  background: #1e1e1e;
  position: relative;
}

.toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 6px 16px;
  background: #2d2d2d;
  border-bottom: 1px solid #404040;
  color: #cccccc;
  font-size: 13px;
}

.toolbar .title {
  font-weight: 600;
  color: #e0e0e0;
}

.toolbar .hint {
  color: #888;
  font-size: 12px;
}

.editor-container {
  flex: 1;
  overflow: hidden;
}

.status-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 3px 16px;
  background: #007acc;
  color: white;
  font-size: 12px;
}

.status-indicator {
  display: flex;
  align-items: center;
  gap: 6px;
}

.status-indicator::before {
  content: '';
  width: 8px;
  height: 8px;
  border-radius: 50%;
  display: inline-block;
}

.status-indicator.connected::before {
  background: #4caf50;
}

.status-indicator.disconnected::before {
  background: #f44336;
}

/* Rename Dialog */
.rename-dialog {
  position: absolute;
  z-index: 1000;
  background: #252526;
  border: 1px solid #454545;
  border-radius: 6px;
  box-shadow: 0 4px 16px rgba(0, 0, 0, 0.5);
  min-width: 300px;
  font-size: 13px;
  color: #cccccc;
}

.rename-header {
  padding: 8px 12px;
  background: #007acc;
  color: white;
  border-radius: 6px 6px 0 0;
  font-weight: 600;
  font-size: 12px;
}

.rename-body {
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.rename-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.rename-row label {
  min-width: 36px;
  color: #999;
  font-size: 12px;
}

.rename-old {
  font-family: monospace;
  color: #d4d4d4;
  background: #333;
  padding: 2px 6px;
  border-radius: 3px;
}

.rename-input {
  flex: 1;
  background: #3c3c3c;
  border: 1px solid #555;
  color: #d4d4d4;
  padding: 4px 8px;
  border-radius: 3px;
  font-family: monospace;
  font-size: 13px;
  outline: none;
}

.rename-input:focus {
  border-color: #007acc;
}

.rename-check label {
  display: flex;
  align-items: center;
  gap: 6px;
  cursor: pointer;
  font-size: 12px;
  color: #bbb;
  min-width: auto;
}

.rename-check input[type="checkbox"] {
  accent-color: #007acc;
}

.rename-footer {
  display: flex;
  justify-content: flex-end;
  gap: 6px;
  padding: 8px 12px;
  border-top: 1px solid #333;
}

.rename-btn {
  padding: 4px 14px;
  border: none;
  border-radius: 3px;
  cursor: pointer;
  font-size: 12px;
}

.rename-ok {
  background: #007acc;
  color: white;
}

.rename-ok:hover {
  background: #0098ff;
}

.rename-cancel {
  background: #3c3c3c;
  color: #ccc;
}

.rename-cancel:hover {
  background: #505050;
}
</style>
