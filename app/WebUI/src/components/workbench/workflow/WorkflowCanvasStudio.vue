<template>
  <div
    class="wf-studio"
    @pointerdown.capture="closeOutsideMenu"
    @focusin="closeOutsideMenu"
    @keydown.esc="dismissOverlay"
  >
    <VueFlow
      v-model:nodes="workflow.nodes.value"
      v-model:edges="workflow.edges.value"
      :fit-view-on-init="true"
      :min-zoom="0.15"
      :max-zoom="1.8"
      class="wf-vue-flow"
      @connect="workflow.onConnect"
      @node-click="onNodeClick"
      @edge-click="onEdgeClick"
      @pane-click="onPaneClick"
    >
      <Background :gap="22" :size="2" pattern-color="var(--wf-dot)" />
      <Controls position="bottom-left" />

      <template #node-workflowNode="nodeProps">
        <WorkflowNodeCard
          :id="nodeProps.id"
          :data="nodeProps.data"
          :selected="nodeProps.id === workflow.selectedNodeId.value"
          :get-field-policy="getFieldPolicy"
          :transcription-runtime-config="transcriptionRuntimeConfig"
          :input-file="workflow.inputFile.value"
          :input-preview-url="workflow.inputPreviewUrl.value"
          :input-preview-kind="workflow.inputPreviewKind.value"
          :output-summary="outputSummary"
          :run-status-text="runStatusText"
          :on-file-change="workflow.onChainFileChange"
          :on-remove="workflow.removeNode"
        />
      </template>
    </VueFlow>

    <div class="wf-island wf-brand">
      <h1>更好的视频</h1>
      <select
        aria-label="界面主题"
        :value="themeMode"
        @change="$emit('update:themeMode', $event.target.value)"
      >
        <option value="auto">自动</option>
        <option value="dark">深色</option>
        <option value="light">浅色</option>
      </select>
      <span class="wf-pill">{{ TRANSCRIPTION_LITE ? "RK3588 NPU" : "NVIDIA GPU" }}</span>
    </div>

    <TopCategoryTabs
      class="wf-island wf-tabs"
      active-category="chain"
      :tabs="CATEGORY_TABS"
      @switch="$emit('switchCategory', $event)"
    />

    <div class="wf-island wf-actions">
      <div class="wf-menu-wrap">
        <button
          type="button"
          class="wf-tool-btn"
          :aria-expanded="menuOpen === 'nodes'"
          @click="toggleMenu('nodes')"
        >
          + 节点 ▾
        </button>
        <div v-if="menuOpen === 'nodes'" class="wf-menu-popover">
          <button
            v-for="item in nodeOptions"
            :key="item.kind"
            type="button"
            class="wf-menu-item"
            @click="addNode(item.kind)"
          >
            {{ item.label }}
          </button>
        </div>
      </div>

      <div class="wf-menu-wrap">
        <button
          type="button"
          class="wf-tool-btn"
          :aria-expanded="menuOpen === 'more'"
          @click="toggleMenu('more')"
        >
          更多 ▾
        </button>
        <div v-if="menuOpen === 'more'" class="wf-menu-popover wf-more">
          <div class="wf-menu-section-title">预设模板</div>
          <button
            v-for="tpl in WORKFLOW_TEMPLATES"
            :key="tpl.id"
            type="button"
            class="wf-menu-item"
            :class="{ 'is-active': workflow.activeTemplate.value === tpl.id }"
            @click="selectTemplate(tpl.id)"
          >
            <span>{{ tpl.label }}</span>
            <span v-if="workflow.activeTemplate.value === tpl.id" class="wf-menu-check">✓</span>
          </button>

          <div class="wf-menu-divider"></div>
          <div class="wf-menu-section-title">画布操作</div>
          <button type="button" class="wf-menu-item" @click="runAutoLayout">自动排版</button>
          <button type="button" class="wf-menu-item" @click="onExportClick">导出 JSON</button>
          <button type="button" class="wf-menu-item" @click="openImportPicker">导入 JSON</button>
        </div>
      </div>

      <input ref="importInput" class="file-input-hidden" type="file" accept=".json,application/json" @change="onImportFileChange" />
      <button type="button" class="wf-run-btn" :disabled="loadingSubmit" @click="runWorkflow">
        <svg width="14" height="14" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">
          <path d="M3.5 2.7a1 1 0 0 1 1.52-.85l8.7 5.3a1 1 0 0 1 0 1.7l-8.7 5.3a1 1 0 0 1-1.52-.85z" />
        </svg>
        {{ loadingSubmit ? "提交中..." : "运行工作流" }}
      </button>
    </div>

    <div
      v-if="submitError || workflow.graphNotice.value || submitWarnings || workflow.selectedEdge.value"
      class="wf-island wf-feedback"
      role="status"
    >
      <span v-if="submitError" class="wf-notice-err">{{ submitError }}</span>
      <span v-if="workflow.graphNotice.value">{{ workflow.graphNotice.value }}</span>
      <span v-if="submitWarnings" class="wf-notice-warn">{{ submitWarnings }}</span>
      <button
        v-if="workflow.selectedEdge.value"
        type="button"
        class="wf-delete-edge"
        @click="workflow.removeEdge(workflow.selectedEdge.value.id)"
      >
        删除连线
      </button>
    </div>

    <div class="wf-status">
      <button
        class="wf-island wf-status-toggle"
        type="button"
        aria-controls="wf-status-drawer"
        :aria-expanded="drawerOpen"
        @click="drawerOpen = !drawerOpen"
      >
        <span class="wf-status-label">任务状态 · {{ runStatusText }}</span>
        <span class="wf-stats">
          节点 {{ workflow.nodes.value.length }} · 连线 {{ workflow.edges.value.length }}
          <small>{{ buildInfo.channel }} <code>{{ buildInfo.gitHash }}</code></small>
        </span>
        <svg width="14" height="14" viewBox="0 0 16 16" fill="none" aria-hidden="true">
          <path d="m3 10 5-5 5 5" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
        </svg>
      </button>
      <section v-show="drawerOpen" id="wf-status-drawer" class="wf-island wf-drawer" aria-label="任务状态">
        <slot />
      </section>
    </div>
  </div>
</template>

<script setup>
import { computed, ref, watch } from "vue";
import { VueFlow, useNodesInitialized, useVueFlow } from "@vue-flow/core";
import { Background } from "@vue-flow/background";
import { Controls } from "@vue-flow/controls";
import "@vue-flow/core/dist/style.css";
import "@vue-flow/core/dist/theme-default.css";
import "@vue-flow/controls/dist/style.css";

import TopCategoryTabs from "../../navigation/TopCategoryTabs.vue";
import { CATEGORY_TABS } from "../../../constants/workbench";
import { TRANSCRIPTION_LITE } from "../../../constants/edition";
import { WORKFLOW_TEMPLATES } from "../../../composables/workbench/useWorkflowGraph";
import { statusText } from "../../../composables/workbench/statusViewBuilders";
import WorkflowNodeCard from "./WorkflowNodeCard.vue";

defineEmits(["update:themeMode", "switchCategory"]);

const props = defineProps({
  themeMode: { type: String, required: true },
  workflow: { type: Object, required: true },
  getFieldPolicy: { type: Function, required: true },
  transcriptionRuntimeConfig: { type: Object, default: null },
  loadingSubmit: { type: Boolean, required: true },
  submitError: { type: String, required: true },
  submitWarnings: { type: String, required: true },
  submitTask: { type: Function, required: true },
  status: { type: Object, default: null },
});

const buildInfo = __BUILD_INFO__;
const nodeOptions = [
  { kind: "enhance", label: "超分增强" },
  { kind: "transcribe", label: "转录与翻译" },
  { kind: "condition", label: "条件判断" },
  { kind: "gate", label: "人工确认" },
];
if (!TRANSCRIPTION_LITE) nodeOptions.push({ kind: "convert", label: "格式转换" });

const importInput = ref(null);
const menuOpen = ref(null);
const drawerOpen = ref(false);

const toggleMenu = (name) => {
  menuOpen.value = menuOpen.value === name ? null : name;
};

const closeOutsideMenu = (event) => {
  if (!event.target.closest(".wf-menu-wrap")) menuOpen.value = null;
};

const dismissOverlay = () => {
  if (menuOpen.value) menuOpen.value = null;
  else drawerOpen.value = false;
};

const addNode = (kind) => {
  menuOpen.value = null;
  props.workflow.addNode(kind);
};

const runWorkflow = async () => {
  if (await props.submitTask()) drawerOpen.value = true;
};

const { fitView } = useVueFlow();
const nodesInitialized = useNodesInitialized();
const fitPending = ref(false);

// 模板会挂载新节点，自动排版则复用已测量的节点。两种情况都等位置更新后再居中。
watch([fitPending, nodesInitialized], ([pending, ready], _, onCleanup) => {
  if (!pending || !ready) return;
  const frame = requestAnimationFrame(() => {
    fitPending.value = false;
    fitView({ padding: 0.16, duration: 220 });
  });
  onCleanup(() => cancelAnimationFrame(frame));
}, { flush: "post" });

const onNodeClick = ({ node }) => {
  props.workflow.selectedNodeId.value = node?.id || "";
  props.workflow.selectedEdgeId.value = "";
};

const onEdgeClick = ({ edge }) => {
  props.workflow.selectedEdgeId.value = edge?.id || "";
  props.workflow.selectedNodeId.value = "";
};

const onPaneClick = () => {
  props.workflow.selectedEdgeId.value = "";
};

const selectTemplate = (templateId) => {
  props.workflow.applyTemplate(templateId);
  menuOpen.value = null;
  fitPending.value = true;
};

const runAutoLayout = () => {
  props.workflow.autoLayout();
  menuOpen.value = null;
  fitPending.value = true;
};

const openImportPicker = () => {
  menuOpen.value = null;
  importInput.value?.click();
};

const onExportClick = () => {
  menuOpen.value = null;
  const json = props.workflow.exportJson();
  const blob = new Blob([json], { type: "application/json;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = `better-video-workflow-${Date.now()}.json`;
  link.click();
  URL.revokeObjectURL(url);
  props.workflow.graphNotice.value = "已导出工作流 JSON 文件。";
};

const onImportFileChange = async (event) => {
  const file = event?.target?.files?.[0];
  if (!file) return;
  const text = await file.text();
  if (props.workflow.importJson(text)) fitPending.value = true;
  event.target.value = "";
};

const describeUpstream = (node) => {
  const kind = node?.data?.kind;
  if (kind === "transcribe") {
    const mode = node.data?.state?.transcribeForm?.transcribeMode;
    if (mode === "subtitled_video") return "带软字幕视频";
    if (mode === "subtitle_and_video_zip") return "字幕 + 视频 ZIP";
    return "字幕与文本 ZIP";
  }
  if (kind === "enhance") return "超分增强媒体";
  if (kind === "convert") return "格式转换产物";
  return "原始媒体";
};

const outputSummary = computed(() => {
  const outNode = props.workflow.nodes.value.find((n) => n.data?.kind === "output");
  if (!outNode) return "无输出节点";
  const incoming = props.workflow.edges.value.filter((e) => e.target === outNode.id);
  if (!incoming.length) return "未连接上游节点";
  const nodeById = new Map(props.workflow.nodes.value.map((n) => [n.id, n]));
  const labels = incoming
    .map((e) => nodeById.get(e.source))
    .filter(Boolean)
    .map(describeUpstream);
  return labels.length ? Array.from(new Set(labels)).join("、") : "未连接上游节点";
});

const runStatusText = computed(() => {
  const st = String(props.status?.status || "").toUpperCase();
  if (!st) return "就绪";
  if (st === "PAUSED" || props.status.children?.some((child) => child.status === "PAUSED")) {
    return "等待人工确认";
  }
  if (st === "PROCESSING") return `处理中 ${Math.round(props.status.progress ?? 0)}%`;
  return statusText(st);
});
</script>

<style scoped>
.wf-studio {
  --wf-dot: color-mix(in srgb, var(--text) 21%, transparent);
  --wf-glass: color-mix(in srgb, var(--surface) 83%, transparent);
  --wf-shadow: 0 4px 18px rgb(0 0 0 / 12%), 0 1px 3px rgb(0 0 0 / 6%);
  background: var(--bg);
}

.wf-island,
.wf-menu-popover,
:deep(.vue-flow__controls) {
  background: var(--wf-glass);
  border: 1px solid var(--border);
  border-radius: 14px;
  box-shadow: var(--wf-shadow);
  -webkit-backdrop-filter: blur(12px);
  backdrop-filter: blur(12px);
  color: var(--text);
}

.wf-brand,
.wf-tabs,
.wf-actions {
  position: absolute;
  top: 14px;
  height: 46px;
  white-space: nowrap;
}

.wf-brand,
.wf-actions,
.wf-run-btn,
.wf-feedback,
.wf-status-toggle {
  display: flex;
  align-items: center;
}

.wf-brand {
  left: 14px;
  gap: 10px;
  padding: 0 12px 0 15px;
}

.wf-brand h1 {
  font: 600 16px "Source Serif 4", serif;
  color: var(--text-strong);
}

.wf-brand select {
  padding: 5px 6px;
  border-radius: 7px;
  font-size: 12px;
  cursor: pointer;
}

.wf-pill {
  font-size: 11px;
  font-weight: 600;
  padding: 4px 8px;
  border-radius: 999px;
  border: 1px solid color-mix(in srgb, var(--accent) 38%, var(--border));
  background: color-mix(in srgb, var(--accent) 13%, transparent);
}

.wf-tabs {
  left: 50%;
  transform: translateX(-50%);
  width: min(328px, calc(100vw - 28px));
}

.wf-tabs :deep(.top-tabs__btn) {
  padding: 0;
  height: 100%;
  font-size: 13px;
}

.wf-tabs :deep(.top-tabs__slider) {
  top: 5px;
  height: calc(100% - 10px);
  border-radius: 9px;
  transform: scaleX(0.9);
}

.wf-actions {
  right: 14px;
  z-index: 2;
  gap: 3px;
  padding: 5px;
}

.wf-tool-btn,
.wf-run-btn {
  height: 34px;
  padding: 0 12px;
  border-radius: 9px;
  font-size: 13px;
}

.wf-tool-btn,
.wf-menu-item {
  color: var(--text);
  background: transparent;
}

.wf-tool-btn:hover,
.wf-tool-btn[aria-expanded="true"],
.wf-menu-item:hover,
.wf-status-toggle:hover {
  background: var(--surface-strong);
  transform: none;
}

.wf-run-btn {
  gap: 6px;
}

.wf-run-btn:disabled {
  cursor: wait;
  opacity: 0.7;
}

.wf-menu-popover {
  position: absolute;
  top: calc(100% + 9px);
  left: 0;
  min-width: 148px;
  max-height: calc(100dvh - 84px);
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: 6px;
  background: color-mix(in srgb, var(--surface) 94%, transparent);
}

.wf-more {
  left: auto;
  right: 0;
  min-width: 240px;
}

.wf-menu-section-title {
  padding: 6px 10px 4px;
  font-size: 11px;
  color: var(--text-muted);
}

.wf-menu-item {
  display: flex;
  justify-content: space-between;
  align-items: center;
  width: 100%;
  padding: 8px 10px;
  border-radius: 8px;
  font-size: 13px;
  font-weight: 500;
}

.wf-menu-item.is-active {
  background: var(--status-processing-bg);
  font-weight: 600;
}

.wf-menu-divider {
  height: 1px;
  background: var(--border);
  margin: 5px 4px;
}

.wf-feedback {
  position: absolute;
  left: 50%;
  bottom: 14px;
  transform: translateX(-50%);
  max-width: min(560px, calc(100vw - 700px));
  max-height: 25vh;
  overflow: auto;
  overflow-wrap: anywhere;
  flex-wrap: wrap;
  justify-content: center;
  gap: 8px;
  padding: 8px 14px;
  border-radius: 20px;
  font-size: 13px;
}

.wf-notice-warn {
  color: var(--status-processing-text);
}

.wf-notice-err {
  color: var(--status-failed-text);
}

.wf-delete-edge {
  padding: 5px 10px;
  border-radius: 999px;
  background: var(--status-failed-bg);
  color: var(--status-failed-text);
  font-size: 12px;
}

.wf-status {
  position: absolute;
  right: 14px;
  bottom: 14px;
}

.wf-status-toggle {
  gap: 12px;
  border-radius: 999px;
  padding: 7px 14px;
  font-size: 13px;
}

.wf-status-toggle[aria-expanded="true"] svg {
  transform: rotate(180deg);
}

.wf-stats {
  display: grid;
  gap: 2px;
  padding-left: 12px;
  border-left: 1px solid var(--border);
  text-align: left;
  font-size: 11px;
  font-weight: 500;
  color: var(--text-muted);
}

.wf-stats small {
  font-size: 10px;
}

.wf-drawer {
  position: absolute;
  right: 0;
  bottom: calc(100% + 10px);
  width: min(520px, calc(100vw - 28px));
  max-height: 68vh;
  overflow: auto;
  overscroll-behavior: contain;
  overflow-wrap: anywhere;
}

.wf-drawer :deep(.workbench-panel--status) {
  background: transparent;
  border: 0;
  padding: 18px;
}

.wf-drawer :deep(.task-pin-field) {
  grid-template-columns: repeat(4, minmax(0, 56px));
  width: min(100%, 254px);
}

.wf-drawer :deep(.task-pin-box) {
  min-width: 0;
}

:deep(.vue-flow__edge-path) {
  stroke: var(--accent);
  stroke-width: 2.2;
}

:deep(.vue-flow__edge.selected .vue-flow__edge-path) {
  stroke: var(--accent-2);
  stroke-width: 3;
}

:deep(.vue-flow__controls) {
  margin: 14px;
  overflow: hidden;
  border-radius: 11px;
}

:deep(.vue-flow__controls-button) {
  padding: 8px;
  background: transparent;
  color: var(--text);
  border-bottom: 1px solid var(--border);
}

:deep(.vue-flow__controls-button:last-child) {
  border-bottom: 0;
}

:deep(.vue-flow__controls-button:hover) {
  transform: none;
  background: var(--surface-strong);
}

:deep(.vue-flow__controls-button svg) {
  fill: currentColor;
}

:deep(.wf-edge--true .vue-flow__edge-path) {
  stroke: #38a875;
}

:deep(.wf-edge--false .vue-flow__edge-path) {
  stroke: #7d8da3;
}

:deep(.wf-edge--error .vue-flow__edge-path) {
  stroke: #e56060;
  stroke-dasharray: 6 4;
}

@media (max-width: 960px) {
  .wf-tabs {
    top: 70px;
  }

  .wf-feedback {
    bottom: 74px;
    max-width: calc(100vw - 112px);
  }
}

@media (max-width: 620px) {
  .wf-brand,
  .wf-actions {
    left: 50%;
    right: auto;
    transform: translateX(-50%);
  }

  .wf-actions {
    top: 126px;
  }

  .wf-menu-popover {
    max-height: calc(100dvh - 196px);
  }

  .wf-status-toggle {
    gap: 7px;
    padding-inline: 10px;
    max-width: calc(100vw - 76px);
  }

  .wf-stats {
    padding-left: 7px;
    flex-shrink: 0;
  }
}
</style>
