<template>
  <div class="tab-bar">
    <div
      v-for="tab in tabs"
      :key="tab.uri"
      :class="['tab', { active: tab.uri === activeUri }]"
      @click="switchTab(tab.uri)"
    >
      <span class="tab-name">{{ tab.name }}</span>
      <span v-if="tab.isDirty" class="dirty-dot">&#9679;</span>
      <button class="tab-close" @click.stop="closeFile(tab.uri)">&times;</button>
    </div>
  </div>
</template>

<script setup lang="ts">
import { useEditorStore } from '../composables/useEditorStore'

const { tabs, activeUri, switchTab, closeFile } = useEditorStore()
</script>

<style scoped>
.tab-bar {
  display: flex;
  background: #2d2d2d;
  border-bottom: 1px solid #404040;
  overflow-x: auto;
  min-height: 35px;
}

.tab-bar::-webkit-scrollbar {
  height: 3px;
}

.tab-bar::-webkit-scrollbar-thumb {
  background: #555;
}

.tab {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 12px;
  cursor: pointer;
  font-size: 13px;
  color: #969696;
  border-right: 1px solid #404040;
  white-space: nowrap;
  min-width: 80px;
  position: relative;
}

.tab:hover {
  color: #cccccc;
}

.tab.active {
  color: #ffffff;
  background: #1e1e1e;
  border-bottom: 2px solid #007acc;
}

.tab-name {
  overflow: hidden;
  text-overflow: ellipsis;
}

.dirty-dot {
  color: #007acc;
  font-size: 10px;
}

.tab-close {
  background: none;
  border: none;
  color: #969696;
  cursor: pointer;
  font-size: 16px;
  padding: 0 2px;
  line-height: 1;
  border-radius: 3px;
  opacity: 0;
}

.tab:hover .tab-close,
.tab.active .tab-close {
  opacity: 1;
}

.tab-close:hover {
  background: #404040;
  color: #ffffff;
}
</style>
