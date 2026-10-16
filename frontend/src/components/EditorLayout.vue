<template>
  <div class="editor-layout">
    <div class="main-area">
      <div class="sidebar">
        <FileExplorer @open-file="onFileOpen" />
      </div>
      <div class="editor-area">
        <div class="toolbar">
          <span class="title">Entity Editor</span>
          <span class="hint">Ctrl+I: 补全缺失字段 | F2: 重命名 | Ctrl+S: 保存 | 语言: Python Entity</span>
        </div>
        <TabBar />
        <EditorPane />
        <div v-if="!activeTab" class="empty-state">
          <div class="empty-title">Entity Language Editor</div>
          <div class="empty-hint">Open or create a .ent file from the explorer to get started</div>
        </div>
        <div class="status-bar">
          <span :class="['status-indicator', connected ? 'connected' : 'disconnected']">
            {{ connected ? 'LSP Connected' : 'Disconnected' }}
          </span>
          <span class="cursor-pos">Ln {{ cursorLine }}, Col {{ cursorCol }}</span>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, onBeforeUnmount, watch } from 'vue'
import FileExplorer from './FileExplorer.vue'
import TabBar from './TabBar.vue'
import EditorPane from './EditorPane.vue'
import { useLSP } from '../composables/useLSP'
import { useEditorStore } from '../composables/useEditorStore'

const { connected, connect, disconnect } = useLSP()
const { activeTab } = useEditorStore()

const cursorLine = computed(() => activeTab.value?.cursorPos.line ?? 1)
const cursorCol = computed(() => activeTab.value?.cursorPos.col ?? 1)

function onFileOpen(_uri: string) {
  // File is already opened via the store
}

onMounted(() => {
  connect()
})

onBeforeUnmount(() => {
  disconnect()
})
</script>

<style scoped>
.editor-layout {
  display: flex;
  flex-direction: column;
  height: 100vh;
  width: 100vw;
  background: #1e1e1e;
}

.main-area {
  display: flex;
  flex: 1;
  overflow: hidden;
}

.sidebar {
  flex-shrink: 0;
}

.editor-area {
  display: flex;
  flex-direction: column;
  flex: 1;
  overflow: hidden;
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

.empty-state {
  position: absolute;
  top: 50%;
  left: 50%;
  transform: translate(-50%, -50%);
  text-align: center;
  color: #888;
  pointer-events: none;
}

.empty-title {
  font-size: 24px;
  font-weight: 300;
  color: #666;
  margin-bottom: 12px;
}

.empty-hint {
  font-size: 14px;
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
</style>
