/**
 * Composable: Monaco Editor + LSP integration.
 *
 * Extracted from EditorPane.vue so that both the file-based editor
 * and the node-based editor (NodeEditor) can share the same LSP
 * features: completion, Ctrl+I (complete missing fields), F2 (rename),
 * diagnostics, and document lifecycle sync (didOpen/didChange/didClose).
 */

import * as monaco from 'monaco-editor'
import { useLSP } from './useLSP'

// The completion provider is language-level (global). Register only once.
let completionProviderRegistered = false

export function useMonacoLSP() {
  const { connected, sendRequest, sendNotification, onDiagnostics } = useLSP()

  // ============ Completion Provider (global, once) ============

  function registerCompletionProvider() {
    if (completionProviderRegistered) return
    completionProviderRegistered = true

    monaco.languages.registerCompletionItemProvider('python', {
      triggerCharacters: ['.', '[', '(', '=', "'", '"', ','],
      provideCompletionItems: async (model, position) => {
        if (!connected.value) return { suggestions: [] }

        const uri = model.uri?.toString()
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

  // ============ Ctrl+I: Complete Missing Fields ============

  function registerCtrlI(editor: monaco.editor.IStandaloneCodeEditor) {
    editor.addCommand(monaco.KeyMod.CtrlCmd | monaco.KeyCode.KeyI, async () => {
      if (!connected.value) return
      const position = editor.getPosition()
      if (!position) return
      const model = editor.getModel()
      if (!model) return

      const uri = model.uri?.toString()
      if (!uri) return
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
        console.error('[useMonacoLSP] Failed to complete fields:', err)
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

  function registerF2(editor: monaco.editor.IStandaloneCodeEditor) {
    editor.addCommand(monaco.KeyCode.F2, async () => {
      if (!connected.value) return
      const position = editor.getPosition()
      if (!position) return
      const model = editor.getModel()
      if (!model) return

      const uri = model.uri?.toString()
      if (!uri) return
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
        console.error('[useMonacoLSP] Rename failed:', err)
      }
    })
  }

  // ============ Ctrl+S: Save (custom handler) ============

  function registerCtrlS(editor: monaco.editor.IStandaloneCodeEditor, saveHandler: () => Promise<void>) {
    editor.addCommand(monaco.KeyMod.CtrlCmd | monaco.KeyCode.KeyS, async () => {
      try {
        await saveHandler()
      } catch (err) {
        console.error('[useMonacoLSP] Save failed:', err)
      }
    })
  }

  // ============ LSP Document Sync ============

  /**
   * Setup LSP document lifecycle sync for an editor.
   * Returns helpers for didOpen/didClose management.
   */
  function setupLSPSync(
    editor: monaco.editor.IStandaloneCodeEditor,
    getUri: () => string,
    versionMap: Map<string, number>,
  ) {
    const openedUris = new Set<string>()

    function sendDidOpen() {
      const uri = getUri()
      if (!uri || openedUris.has(uri)) return
      openedUris.add(uri)
      const version = versionMap.get(uri) || 1
      versionMap.set(uri, version)
      sendNotification('textDocument/didOpen', {
        textDocument: {
          uri,
          languageId: 'python',
          version,
          text: editor.getValue(),
        },
      })
    }

    function sendDidChange() {
      const uri = getUri()
      if (!uri) return
      const version = (versionMap.get(uri) || 0) + 1
      versionMap.set(uri, version)
      sendNotification('textDocument/didChange', {
        textDocument: { uri, version },
        contentChanges: [{ text: editor.getValue() }],
      })
    }

    function sendDidCloseAll() {
      for (const uri of openedUris) {
        sendNotification('textDocument/didClose', { textDocument: { uri } })
      }
      openedUris.clear()
    }

    return { sendDidOpen, sendDidChange, sendDidCloseAll }
  }

  // ============ Diagnostics ============

  function applyDiagnosticsToModel(model: monaco.editor.ITextModel, diagnostics: any[]) {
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
    monaco.editor.setModelMarkers(model, 'entity-validator', markers)
  }

  function clearDiagnostics(model: monaco.editor.ITextModel) {
    monaco.editor.setModelMarkers(model, 'entity-validator', [])
  }

  function subscribeDiagnostics(handler: (uri: string, diagnostics: any[]) => void) {
    onDiagnostics((params) => {
      handler(params.uri, params.diagnostics)
    })
  }

  return {
    connected,
    // Completion
    registerCompletionProvider,
    // Commands
    registerCtrlI,
    registerF2,
    registerCtrlS,
    // LSP sync
    setupLSPSync,
    // Diagnostics
    applyDiagnosticsToModel,
    clearDiagnostics,
    subscribeDiagnostics,
  }
}

// ============ Internal Helpers ============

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

function mapSeverity(sev: number): monaco.MarkerSeverity {
  switch (sev) {
    case 1: return monaco.MarkerSeverity.Error
    case 2: return monaco.MarkerSeverity.Warning
    case 3: return monaco.MarkerSeverity.Info
    case 4: return monaco.MarkerSeverity.Hint
    default: return monaco.MarkerSeverity.Error
  }
}
