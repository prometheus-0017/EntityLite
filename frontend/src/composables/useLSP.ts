import { ref } from 'vue'

const connected = ref(false)

let ws: WebSocket | null = null
let requestId = 1
let pendingRequests = new Map<number, { resolve: (v: any) => void; reject: (e: any) => void }>()
let reconnectTimer: ReturnType<typeof setTimeout> | null = null
let diagnosticsCallbacks: Array<(params: any) => void> = []

export function useLSP() {
  function connect() {
    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
    const wsUrl = `${protocol}//${window.location.host}/lsp`

    try {
      ws = new WebSocket(wsUrl)

      ws.onopen = () => {
        connected.value = true
        console.log('[LSP] Connected')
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
          sendNotification('initialized', {})
        })
      }

      ws.onmessage = (event) => {
        const msg = JSON.parse(event.data)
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
    reconnectTimer = setTimeout(connect, 3000)
  }

  function sendRequest(method: string, params: any): Promise<any> {
    return new Promise((resolve, reject) => {
      const id = requestId++
      pendingRequests.set(id, { resolve, reject })
      const msg = JSON.stringify({ jsonrpc: '2.0', id, method, params })
      ws?.send(msg)
    })
  }

  function sendNotification(method: string, params: any) {
    ws?.send(JSON.stringify({ jsonrpc: '2.0', method, params }))
  }

  function handleMessage(msg: any) {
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

    if (msg.method === 'textDocument/publishDiagnostics') {
      for (const cb of diagnosticsCallbacks) {
        cb(msg.params)
      }
    }
  }

  function onDiagnostics(callback: (params: any) => void) {
    diagnosticsCallbacks.push(callback)
  }

  function disconnect() {
    if (reconnectTimer) clearTimeout(reconnectTimer)
    ws?.close()
    ws = null
    connected.value = false
  }

  return {
    connected,
    connect,
    disconnect,
    sendRequest,
    sendNotification,
    onDiagnostics,
  }
}
