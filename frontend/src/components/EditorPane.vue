<template>
  <div ref="editorContainer" class="editor-pane"></div>
</template>

<script setup lang="ts">
import { ref, onMounted, onBeforeUnmount, watch, nextTick } from 'vue'
import * as monaco from 'monaco-editor'
import { useEditorStore } from '../composables/useEditorStore'
import { useLSP } from '../composables/useLSP'

const self = globalThis as any
self.MonacoEnvironment = {
  getWorker(_: string, _label: string) {
    return new Worker(new URL('monaco-editor/esm/vs/editor/editor.worker.js', import.meta.url), { type: 'module' })
  },
}

const editorContainer = ref<HTMLDivElement>()
const { tabs, activeUri, activeTab, markDirty, saveCursorPosition, saveScrollPosition } = useEditorStore()
const { connected, sendRequest, sendNotification, onDiagnostics } = useLSP()

let editor: monaco.editor.IStandaloneCodeEditor | null = null
let versionMap = new Map<string, number>()

// Track which URIs have been opened in LSP
let openedUris = new Set<string>()

// Rename dialog state (inline)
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

// Diagnostics storage per URI
let diagnosticsMap = new Map<string, any[]>()

function getActiveDocumentUri(): string {
  return activeUri.value || ''
}

onMounted(() => {
  if (!editorContainer.value) return

  editor = monaco.editor.create(editorContainer.value, {
    value: '',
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

  // Cursor position tracking
  editor.onDidChangeCursorPosition((e) => {
    const uri = getActiveDocumentUri()
    if (uri) {
      saveCursorPosition(uri, { line: e.position.lineNumber, col: e.position.column })
    }
  })

  // Scroll position tracking (for tab switching)
  editor.onDidScrollChange((e) => {
    const uri = getActiveDocumentUri()
    if (uri && e.scrollTopChanged) {
      saveScrollPosition(uri, { top: e.scrollTop, left: e.scrollLeft })
    }
  })

  // Content change → LSP didChange + mark dirty
  editor.onDidChangeModelContent(() => {
    const uri = getActiveDocumentUri()
    if (!uri) return
    markDirty(uri)
    const version = (versionMap.get(uri) || 0) + 1
    versionMap.set(uri, version)
    sendNotification('textDocument/didChange', {
      textDocument: { uri, version },
      contentChanges: [{ text: editor?.getValue() || '' }],
    })
  })

  // Handle diagnostics from LSP
  onDiagnostics((params) => {
    const { uri, diagnostics } = params
    diagnosticsMap.set(uri, diagnostics)
    applyDiagnosticsToModel(uri, diagnostics)
  })

  registerCompletionProvider()
  registerCtrlI()
  registerF2()
  registerCtrlS()

  syncEditorToActiveTab()
})

// Switch model when the active tab changes (or on mount)
watch(activeUri, () => {
  syncEditorToActiveTab()
})

function syncEditorToActiveTab() {
  if (!editor) return
  const uri = activeUri.value
  if (!uri) return
  const tab = tabs.value.find(t => t.uri === uri)
  if (!tab || editor.getModel() === tab.model) return

  editor.setModel(tab.model)
  // Restore cursor and scroll
  editor.setPosition(new monaco.Position(tab.cursorPos.line, tab.cursorPos.col))
  nextTick(() => {
    editor?.setScrollTop(tab.scrollPos.top)
    editor?.setScrollLeft(tab.scrollPos.left)
  })
  // Send didOpen if not already opened in this LSP session
  if (!openedUris.has(uri)) {
    openedUris.add(uri)
    const version = versionMap.get(uri) || 1
    versionMap.set(uri, version)
    sendNotification('textDocument/didOpen', {
      textDocument: {
        uri,
        languageId: 'python',
        version,
        text: tab.model.getValue(),
      },
    })
  }
  editor.focus()
}

function applyDiagnosticsToModel(uri: string, diagnostics: any[]) {
  // Find the model for this URI
  const tab = tabs.value.find(t => t.uri === uri)
  if (!tab) return

  const markers: monaco.editor.IMarkerData[] = []
  for (const d of diagnostics) {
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
  monaco.editor.setModelMarkers(tab.model, 'entity-validator', markers)
}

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
      if (!connected.value) return { suggestions: [] }

      const uri = model.uri?.toString() || getActiveDocumentUri()
      if (!uri) return { suggestions: [] }

      try {
        const result = await sendRequest('textDocument/completion', {
          textDocument: { uri },
          position: { line: position.lineNumber - 1, character: position.column - 1 },
        })

        if (!result) return { suggestions: [] }
        const items = result.items || []
        return {
          suggestions: items.map((item: any) => {
            let range = getWordRangeAtPosition(model, position)
            if (item.data === 'union_value') {
              const line = model.getLineContent(position.lineNumber)
              const eqMatch = line.match(/^(\s*\w+\s*=\s*)/)
              if (eqMatch) {
                const afterEqCol = eqMatch[1].length + 1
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
            if (item.data === 'pk_value') {
              const line = model.getLineContent(position.lineNumber)
              const before = line.substring(0, position.column - 1)
              const delimMatch = before.match(/^(.*[=\[,]\s*['"]?)/)
              if (delimMatch) {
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
      } catch {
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
  editor.addCommand(monaco.KeyMod.CtrlCmd | monaco.KeyCode.KeyI, async () => {
    if (!editor || !connected.value) return
    const position = editor.getPosition()
    if (!position) return
    const model = editor.getModel()
    if (!model) return

    const uri = model.uri?.toString() || getActiveDocumentUri()
    const lineContent = model.getLineContent(position.lineNumber)
    const classMatch = lineContent.match(/^\s*class\s+(\w+)/)
    if (!classMatch) return

    try {
      const result = await sendRequest('entity/completeFields', {
        textDocument: { uri },
        position: { line: position.lineNumber - 1, character: position.column - 1 },
      })
      if (result?.fields?.length > 0) {
        insertMissingFields(editor, position, result.fields)
      }
    } catch (err) {
      console.error('[EditorPane] Failed to complete fields:', err)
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

  let indent = '    '
  const classLine = model.getLineContent(classPos.lineNumber)
  const classIndent = classLine.match(/^(\s*)/)?.[1] || ''
  indent = classIndent + '    '

  let lastFieldLine = classPos.lineNumber
  let lineNum = classPos.lineNumber + 1
  while (lineNum <= model.getLineCount()) {
    const line = model.getLineContent(lineNum)
    const trimmed = line.trim()
    if (trimmed === '' || trimmed.startsWith('#')) { lineNum++; continue }
    const lineIndent = line.match(/^(\s*)/)?.[1] || ''
    if (lineIndent.length > classIndent.length) { lastFieldLine = lineNum; lineNum++ }
    else break
  }

  const insertions = fields.map(f => {
    if (f.has_value && f.value_repr) return `${indent}${f.name} = ${f.value_repr}`
    return `${indent}${f.name}`
  })
  const insertText = insertions.join('\n') + '\n'

  const insertPos = new monaco.Position(lastFieldLine + 1, 1)
  ed.executeEdits('complete-fields', [{
    range: new monaco.Range(insertPos.lineNumber, 1, insertPos.lineNumber, 1),
    text: insertText,
    forceMoveMarkers: true,
  }])
}

// ============ F2: Rename ============

function registerF2() {
  if (!editor) return
  editor.addCommand(monaco.KeyCode.F2, async () => {
    if (!editor || !connected.value) return
    const position = editor.getPosition()
    if (!position) return
    const model = editor.getModel()
    if (!model) return

    const uri = model.uri?.toString() || getActiveDocumentUri()
    const lineContent = model.getLineContent(position.lineNumber)
    const wordAtCursor = model.getWordAtPosition(position)
    if (!wordAtCursor) return

    const word = wordAtCursor.word
    const classMatch = lineContent.match(/^\s*class\s+(\w+)/)

    let symbolType: 'class' | 'field' = 'field'
    let className = ''

    if (classMatch && classMatch[1] === word) {
      symbolType = 'class'
      className = word
    } else {
      const classDeclMatch = lineContent.match(/^\s*class\s+(\w+)/)
      if (classDeclMatch) return
      for (let i = position.lineNumber - 1; i >= 1; i--) {
        const l = model.getLineContent(i)
        const m = l.match(/^\s*class\s+(\w+)/)
        if (m) { className = m[1]; break }
      }
      if (!className) return
      symbolType = 'field'
    }

    let hasBases = false
    let hasDerived = false
    try {
      const info = await sendRequest('entity/renameInfo', {
        textDocument: { uri },
        className,
        symbolType,
        symbolName: word,
      })
      hasBases = info?.hasBases ?? false
      hasDerived = info?.hasDerived ?? false
    } catch {}

    // Prompt for new name using browser prompt (simpler than custom dialog for now)
    const newName = window.prompt(`Rename '${word}' to:`, word)
    if (!newName || newName === word) return

    try {
      const result = await sendRequest('entity/rename', {
        textDocument: { uri },
        symbolType,
        oldName: word,
        newName,
        className,
        renameBases: false,
        renameDerived: false,
      })

      if (result?.edits?.length > 0) {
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
      console.error('[EditorPane] Rename failed:', err)
    }
  })
}

// ============ Ctrl+S: Save ============

function registerCtrlS() {
  if (!editor) return
  editor.addCommand(monaco.KeyMod.CtrlCmd | monaco.KeyCode.KeyS, async () => {
    const uri = getActiveDocumentUri()
    if (!uri) return
    try {
      const { saveFile } = useEditorStore()
      await saveFile(uri)
    } catch (err) {
      console.error('[EditorPane] Save failed:', err)
    }
  })
}

onBeforeUnmount(() => {
  // Close all open documents in LSP
  for (const uri of openedUris) {
    sendNotification('textDocument/didClose', { textDocument: { uri } })
  }
  editor?.dispose()
})
</script>

<style scoped>
.editor-pane {
  flex: 1;
  overflow: hidden;
}
</style>
