<template>
  <div class="file-explorer">
    <div class="explorer-header">
      <span class="explorer-title">EXPLORER</span>
      <div class="explorer-actions">
        <button class="action-btn" title="New File" @click="showNewFileDialog = true">+</button>
        <button class="action-btn" title="Refresh" @click="loadFiles">&#8635;</button>
      </div>
    </div>
    <div class="file-list">
      <div
        v-for="file in files"
        :key="file"
        :class="['file-item', { active: isActive(file) }]"
        @click="openFile(file)"
      >
        <span class="file-icon">&#128196;</span>
        <span class="file-name">{{ getFileName(file) }}</span>
      </div>
      <div v-if="files.length === 0" class="empty-hint">No .ent files found</div>
    </div>

    <!-- New File Dialog -->
    <div v-if="showNewFileDialog" class="new-file-overlay" @click.self="showNewFileDialog = false">
      <div class="new-file-dialog">
        <div class="dialog-title">New File</div>
        <input
          ref="newFileInput"
          v-model="newFileName"
          class="dialog-input"
          placeholder="filename.ent"
          @keydown.enter="createNewFile"
          @keydown.escape="showNewFileDialog = false"
        />
        <div class="dialog-buttons">
          <button class="dialog-btn ok" @click="createNewFile">Create</button>
          <button class="dialog-btn cancel" @click="showNewFileDialog = false">Cancel</button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, onMounted, nextTick, watch } from 'vue'
import { listFiles, readFile, createFile } from '../api/fileApi'
import { useEditorStore } from '../composables/useEditorStore'
import { useLSP } from '../composables/useLSP'

const emit = defineEmits<{
  (e: 'open-file', uri: string): void
}>()

const files = ref<string[]>([])
const showNewFileDialog = ref(false)
const newFileName = ref('')
const newFileInput = ref<HTMLInputElement>()
const { openFile: openTab } = useEditorStore()
const { connected } = useLSP()

watch(showNewFileDialog, async (val) => {
  if (val) {
    newFileName.value = ''
    await nextTick()
    newFileInput.value?.focus()
  }
})

async function loadFiles() {
  try {
    files.value = await listFiles()
  } catch (err) {
    console.error('[FileExplorer] Failed to load files:', err)
  }
}

function getFileName(path: string): string {
  return path.split(/[\\/]/).pop() || path
}

function isActive(path: string): boolean {
  // Simple check - could be enhanced to track active file
  return false
}

async function openFile(path: string) {
  try {
    const info = await readFile(path)
    openTab(info.uri, info.content, info.name)
    emit('open-file', info.uri)
  } catch (err) {
    console.error('[FileExplorer] Failed to open file:', err)
  }
}

async function createNewFile() {
  let name = newFileName.value.trim()
  if (!name) return
  if (!name.endsWith('.ent')) name += '.ent'

  try {
    await createFile(name, '')
    showNewFileDialog.value = false
    await loadFiles()
    // Auto-open the new file
    await openFile(name)
  } catch (err) {
    console.error('[FileExplorer] Failed to create file:', err)
  }
}

onMounted(() => {
  loadFiles()
})

// Reload the file list when the backend connection is (re-)established
watch(connected, (val) => {
  if (val) loadFiles()
})
</script>

<style scoped>
.file-explorer {
  display: flex;
  flex-direction: column;
  height: 100%;
  background: #252526;
  border-right: 1px solid #404040;
  width: 220px;
  min-width: 180px;
}

.explorer-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 8px 12px;
  background: #2d2d2d;
  border-bottom: 1px solid #404040;
}

.explorer-title {
  font-size: 11px;
  font-weight: 600;
  color: #cccccc;
  letter-spacing: 0.5px;
}

.explorer-actions {
  display: flex;
  gap: 4px;
}

.action-btn {
  background: none;
  border: none;
  color: #cccccc;
  cursor: pointer;
  font-size: 16px;
  padding: 2px 6px;
  border-radius: 3px;
  line-height: 1;
}

.action-btn:hover {
  background: #404040;
}

.file-list {
  flex: 1;
  overflow-y: auto;
  padding: 4px 0;
}

.file-item {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 4px 12px;
  cursor: pointer;
  font-size: 13px;
  color: #cccccc;
}

.file-item:hover {
  background: #2a2d2e;
}

.file-item.active {
  background: #37373d;
}

.file-icon {
  font-size: 14px;
  flex-shrink: 0;
}

.file-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.empty-hint {
  padding: 12px;
  color: #888;
  font-size: 12px;
  text-align: center;
}

.new-file-overlay {
  position: fixed;
  top: 0;
  left: 0;
  right: 0;
  bottom: 0;
  background: rgba(0, 0, 0, 0.4);
  display: flex;
  align-items: center;
  justify-content: center;
  z-index: 2000;
}

.new-file-dialog {
  background: #252526;
  border: 1px solid #454545;
  border-radius: 6px;
  padding: 16px;
  min-width: 300px;
  box-shadow: 0 4px 16px rgba(0, 0, 0, 0.5);
}

.dialog-title {
  font-size: 14px;
  font-weight: 600;
  color: #cccccc;
  margin-bottom: 12px;
}

.dialog-input {
  width: 100%;
  background: #3c3c3c;
  border: 1px solid #555;
  color: #d4d4d4;
  padding: 6px 10px;
  border-radius: 3px;
  font-size: 13px;
  outline: none;
  box-sizing: border-box;
}

.dialog-input:focus {
  border-color: #007acc;
}

.dialog-buttons {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 12px;
}

.dialog-btn {
  padding: 5px 16px;
  border: none;
  border-radius: 3px;
  cursor: pointer;
  font-size: 12px;
}

.dialog-btn.ok {
  background: #007acc;
  color: white;
}

.dialog-btn.ok:hover {
  background: #0098ff;
}

.dialog-btn.cancel {
  background: #3c3c3c;
  color: #ccc;
}

.dialog-btn.cancel:hover {
  background: #505050;
}
</style>
