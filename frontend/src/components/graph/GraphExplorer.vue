<template>
  <div class="graph-explorer">
    <div class="explorer-header">
      <span class="explorer-title">GRAPH NODES</span>
      <div class="explorer-actions">
        <button class="action-btn" title="新增根下节点" @click="addChild(treeRoot)">+</button>
        <button class="action-btn" title="刷新" @click="reload">&#8635;</button>
      </div>
    </div>
    <div class="tree-list">
      <NodeTreeItem
        v-if="treeRoot"
        :node="treeRoot"
        :selected-id="selectedId"
        :depth="0"
        @select="onSelect"
      />
      <div v-else-if="error" class="empty-hint error">{{ error }}</div>
      <div v-else class="empty-hint">Loading…</div>
    </div>
    <div class="explorer-footer">E: 含实体节点 | 点击选中</div>
  </div>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { createNode, getTree } from '../../api/graphApi'
import type { TreeNode } from '../../api/graphApi'
import NodeTreeItem from './NodeTreeItem.vue'

const props = defineProps<{
  selectedId: string | null
}>()

const emit = defineEmits<{
  (e: 'select', node: TreeNode): void
}>()

const treeRoot = ref<TreeNode | null>(null)
const error = ref('')

async function reload() {
  error.value = ''
  try {
    treeRoot.value = await getTree()
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
    console.error('[GraphExplorer] Failed to load tree:', err)
  }
}

function onSelect(node: TreeNode) {
  emit('select', node)
}

async function addChild(parent: TreeNode | null) {
  if (!parent) return
  try {
    await createNode(parent.id)
    await reload()
  } catch (err) {
    console.error('[GraphExplorer] Failed to create node:', err)
  }
}

defineExpose({ reload })

onMounted(reload)
</script>

<style scoped>
.graph-explorer {
  display: flex;
  flex-direction: column;
  height: 100%;
  background: #252526;
  border-right: 1px solid #404040;
  width: 240px;
  min-width: 200px;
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

.tree-list {
  flex: 1;
  overflow: auto;
  padding: 4px 0;
}

.explorer-footer {
  padding: 6px 12px;
  border-top: 1px solid #404040;
  color: #777;
  font-size: 11px;
}

.empty-hint {
  padding: 12px;
  color: #888;
  font-size: 12px;
  text-align: center;
}

.empty-hint.error {
  color: #f48771;
}
</style>
