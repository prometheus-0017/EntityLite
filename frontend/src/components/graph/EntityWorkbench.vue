<template>
  <div class="entity-workbench">
    <div class="wb-sidebar">
      <GraphExplorer ref="explorer" :selected-id="selectedId" @select="onSelect" />
    </div>
    <div class="wb-main">
      <div class="wb-header">
        <span class="wb-title">
          {{ selected ? (selected.entityName ? `实体:${selected.entityName}` : `节点:${selected.id}`) : '实体工作台' }}
        </span>
        <div v-if="selectedId" class="wb-switch">
          <button :class="['switch-btn', { active: mode === 'table' }]" @click="mode = 'table'">表格</button>
          <button :class="['switch-btn', { active: mode === 'code' }]" @click="mode = 'code'">代码</button>
        </div>
      </div>
      <div class="wb-content">
        <EntityTable
          v-if="selectedId && mode === 'table'"
          :key="'table-' + selectedId"
          :node-id="selectedId"
          @changed="refreshTree"
        />
        <NodeEditor
          v-else-if="selectedId && mode === 'code'"
          :key="'code-' + selectedId"
          :node-id="selectedId"
          @saved="refreshTree"
        />
        <div v-else class="wb-empty">
          <div class="wb-empty-title">Entity Table Workbench</div>
          <div class="wb-empty-hint">从左侧选择一个节点:含实体的节点可编辑表格,所有节点均可编辑代码</div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import GraphExplorer from './GraphExplorer.vue'
import EntityTable from './EntityTable.vue'
import NodeEditor from './NodeEditor.vue'
import type { TreeNode } from '../../api/graphApi'

const explorer = ref<InstanceType<typeof GraphExplorer>>()
const selectedId = ref<string | null>(null)
const selectedNode = ref<TreeNode | null>(null)
const mode = ref<'table' | 'code'>('table')

const selected = computed(() => selectedNode.value)

function onSelect(node: TreeNode) {
  selectedId.value = node.id
  selectedNode.value = node
  // Entities open as tables; bare structural nodes open the code editor.
  mode.value = node.hasEntity ? 'table' : 'code'
}

function refreshTree() {
  explorer.value?.reload()
}
</script>

<style scoped>
.entity-workbench {
  display: flex;
  flex: 1;
  overflow: hidden;
}

.wb-sidebar {
  flex-shrink: 0;
}

.wb-main {
  display: flex;
  flex-direction: column;
  flex: 1;
  overflow: hidden;
}

.wb-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 6px 16px;
  background: #2d2d2d;
  border-bottom: 1px solid #404040;
}

.wb-title {
  color: #e0e0e0;
  font-size: 13px;
  font-weight: 600;
}

.wb-switch {
  display: flex;
  gap: 2px;
  background: #252526;
  border: 1px solid #404040;
  border-radius: 4px;
  padding: 2px;
}

.switch-btn {
  background: none;
  border: none;
  color: #aaa;
  font-size: 12px;
  padding: 3px 14px;
  border-radius: 3px;
  cursor: pointer;
}

.switch-btn.active {
  background: #007acc;
  color: white;
}

.wb-content {
  flex: 1;
  overflow: hidden;
  display: flex;
  flex-direction: column;
}

.wb-content > * {
  flex: 1;
  min-height: 0;
}

.wb-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  color: #888;
  height: 100%;
}

.wb-empty-title {
  font-size: 24px;
  font-weight: 300;
  color: #666;
  margin-bottom: 12px;
}

.wb-empty-hint {
  font-size: 13px;
}
</style>
