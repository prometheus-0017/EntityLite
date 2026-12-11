<template>
  <div ref="editorContainer" class="editor-pane"></div>
</template>

<script setup lang="ts">
import { ref, onMounted, onBeforeUnmount, watch, nextTick } from 'vue'
import * as monaco from 'monaco-editor'
import { useEditorStore } from '../composables/useEditorStore'
import { useMonacoLSP } from '../composables/useMonacoLSP'

const self = globalThis as any
self.MonacoEnvironment = {
  getWorker(_: string, _label: string) {
    return new Worker(new URL('monaco-editor/esm/vs/editor/editor.worker.js', import.meta.url), { type: 'module' })
  },
}

const editorContainer = ref<HTMLDivElement>()
const { tabs, activeUri, activeTab, markDirty, saveCursorPosition, saveScrollPosition, saveFile } = useEditorStore()
const {
  connected,
  registerCompletionProvider,
  registerCtrlI,
  registerF2,
  registerCtrlS,
  setupLSPSync,
  applyDiagnosticsToModel,
  subscribeDiagnostics,
} = useMonacoLSP()

let editor: monaco.editor.IStandaloneCodeEditor | null = null
const versionMap = new Map<string, number>()
let lspSync: ReturnType<typeof setupLSPSync> | null = null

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

  // Setup LSP document sync once
  lspSync = setupLSPSync(editor, getActiveDocumentUri, versionMap)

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

  // Content change → mark dirty + LSP didChange
  editor.onDidChangeModelContent(() => {
    const uri = getActiveDocumentUri()
    if (!uri) return
    markDirty(uri)
    lspSync?.sendDidChange()
  })

  // Handle diagnostics from LSP
  subscribeDiagnostics((uri, diagnostics) => {
    const tab = tabs.value.find(t => t.uri === uri)
    if (tab) applyDiagnosticsToModel(tab.model, diagnostics)
  })

  // Register LSP features
  registerCompletionProvider()
  registerCtrlI(editor)
  registerF2(editor)
  registerCtrlS(editor, async () => {
    const uri = getActiveDocumentUri()
    if (uri) await saveFile(uri)
  })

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
  lspSync?.sendDidOpen()
  editor.focus()
}

onBeforeUnmount(() => {
  lspSync?.sendDidCloseAll()
  editor?.dispose()
})
</script>

<style scoped>
.editor-pane {
  flex: 1;
  overflow: hidden;
}
</style>
