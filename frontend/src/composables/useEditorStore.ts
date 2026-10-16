import { ref, computed, markRaw } from 'vue'
import * as monaco from 'monaco-editor'
import { writeFile as apiWriteFile } from '../api/fileApi'

export interface TabState {
  uri: string
  name: string
  model: monaco.editor.ITextModel
  isDirty: boolean
  cursorPos: { line: number; col: number }
  scrollPos: { top: number; left: number }
}

const tabs = ref<TabState[]>([])
const activeUri = ref<string | null>(null)

export function useEditorStore() {
  const activeTab = computed(() => tabs.value.find(t => t.uri === activeUri.value) || null)

  function openFile(uri: string, content: string, name: string) {
    // Canonicalize to Monaco's URI form so model.uri.toString() matches this key
    const canonicalUri = monaco.Uri.parse(uri).toString()
    const existing = tabs.value.find(t => t.uri === canonicalUri)
    if (existing) {
      activeUri.value = canonicalUri
      return
    }

    const model = monaco.editor.createModel(content, 'python', monaco.Uri.parse(canonicalUri))
    tabs.value.push({
      uri: canonicalUri,
      name,
      model: markRaw(model),
      isDirty: false,
      cursorPos: { line: 1, col: 1 },
      scrollPos: { top: 0, left: 0 },
    })
    activeUri.value = canonicalUri
  }

  function closeFile(uri: string) {
    const idx = tabs.value.findIndex(t => t.uri === uri)
    if (idx === -1) return

    const tab = tabs.value[idx]
    tab.model.dispose()
    tabs.value.splice(idx, 1)

    if (activeUri.value === uri) {
      if (tabs.value.length > 0) {
        const newIdx = Math.min(idx, tabs.value.length - 1)
        activeUri.value = tabs.value[newIdx].uri
      } else {
        activeUri.value = null
      }
    }
  }

  function switchTab(uri: string) {
    activeUri.value = uri
  }

  function markDirty(uri: string) {
    const tab = tabs.value.find(t => t.uri === uri)
    if (tab) tab.isDirty = true
  }

  function markClean(uri: string) {
    const tab = tabs.value.find(t => t.uri === uri)
    if (tab) tab.isDirty = false
  }

  function saveCursorPosition(uri: string, pos: { line: number; col: number }) {
    const tab = tabs.value.find(t => t.uri === uri)
    if (tab) tab.cursorPos = pos
  }

  function saveScrollPosition(uri: string, pos: { top: number; left: number }) {
    const tab = tabs.value.find(t => t.uri === uri)
    if (tab) tab.scrollPos = pos
  }

  function extractPathFromUri(uri: string): string {
    // file:///c%3A/path/to/file.ent -> c:/path/to/file.ent (decoded)
    if (uri.startsWith('file:///')) {
      return decodeURIComponent(uri.substring(8))
    }
    return uri
  }

  function extractRelativePath(uri: string, workspaceRoot: string): string {
    const fullPath = extractPathFromUri(uri)
    if (fullPath.startsWith(workspaceRoot)) {
      let rel = fullPath.substring(workspaceRoot.length)
      if (rel.startsWith('/') || rel.startsWith('\\')) rel = rel.substring(1)
      return rel
    }
    return fullPath
  }

  async function saveFile(uri: string) {
    const tab = tabs.value.find(t => t.uri === uri)
    if (!tab) return

    const content = tab.model.getValue()
    const path = extractPathFromUri(uri)
    // Extract relative path from URI for the API
    // The URI is like file:///workspace/file.ent, we need just the relative part
    const parts = path.split(/[\\/]/)
    // Find the workspace directory name and take everything after it
    const workspaceIdx = parts.findIndex(p => p === 'workspace')
    const relativePath = workspaceIdx >= 0 ? parts.slice(workspaceIdx + 1).join('/') : parts.pop() || ''

    await apiWriteFile(relativePath, content)
    markClean(uri)
  }

  return {
    tabs,
    activeUri,
    activeTab,
    openFile,
    closeFile,
    switchTab,
    markDirty,
    markClean,
    saveCursorPosition,
    saveScrollPosition,
    saveFile,
    extractPathFromUri,
  }
}
