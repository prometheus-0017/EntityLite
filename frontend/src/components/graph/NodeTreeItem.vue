<template>
  <div class="tree-item">
    <div
      :class="['tree-row', { active: node.id === selectedId }]"
      :style="{ paddingLeft: depth * 14 + 8 + 'px' }"
      :title="node.id"
      @click="$emit('select', node)"
    >
      <span
        v-if="node.children.length"
        class="toggle"
        @click.stop="open = !open"
      >{{ open ? '▾' : '▸' }}</span>
      <span v-else class="toggle placeholder"></span>
      <span :class="['node-icon', node.hasEntity ? 'entity' : 'plain']">{{ node.hasEntity ? 'E' : 'N' }}</span>
      <span class="node-label">{{ node.entityName || node.id }}</span>
      <span v-if="node.missing" class="node-missing">(missing)</span>
    </div>
    <template v-if="open">
      <NodeTreeItem
        v-for="child in node.children"
        :key="child.id"
        :node="child"
        :selected-id="selectedId"
        :depth="depth + 1"
        @select="$emit('select', $event)"
      />
    </template>
  </div>
</template>

<script setup lang="ts">
import { ref } from 'vue'
import type { TreeNode } from '../../api/graphApi'

defineProps<{
  node: TreeNode
  selectedId: string | null
  depth: number
}>()

defineEmits<{
  (e: 'select', node: TreeNode): void
}>()

const open = ref(true)
</script>

<style scoped>
.tree-row {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 3px 8px;
  cursor: pointer;
  font-size: 13px;
  color: #cccccc;
  white-space: nowrap;
  overflow: hidden;
}

.tree-row:hover {
  background: #2a2d2e;
}

.tree-row.active {
  background: #37373d;
}

.toggle {
  width: 12px;
  flex-shrink: 0;
  color: #888;
  font-size: 10px;
  text-align: center;
}

.toggle.placeholder {
  display: inline-block;
}

.node-icon {
  flex-shrink: 0;
  width: 16px;
  height: 16px;
  line-height: 16px;
  text-align: center;
  font-size: 10px;
  font-weight: 700;
  border-radius: 3px;
}

.node-icon.entity {
  background: #007acc;
  color: white;
}

.node-icon.plain {
  background: #4a4a4a;
  color: #bbb;
}

.node-label {
  overflow: hidden;
  text-overflow: ellipsis;
}

.node-missing {
  color: #f48771;
  font-size: 11px;
}
</style>
