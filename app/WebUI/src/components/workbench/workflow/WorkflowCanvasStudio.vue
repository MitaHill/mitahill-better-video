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
      :default-viewport="initialViewport"
      :fit-view-on-init="!initialViewport"
      :nodes-connectable="!workflow.legacy.value"
      :delete-key-code="workflow.legacy.value ? null : 'Backspace'"
      @init="restoreViewport"
      @viewport-change="workflow.viewport.value = $event"
      :min-zoom="0.15"
      :max-zoom="1.8"
      class="wf-vue-flow"
      @connect="workflow.onConnect"
      @node-click="onNodeClick"
      @edge-click="onEdgeClick"
      @pane-click="onPaneClick"
    >
      <Background :gap="22" :size="2" pattern-color="var(--wf-dot)" />
      <Controls v-localize-controls position="bottom-left" :show-interactive="!workflow.legacy.value" />

      <template #node-workflowNode="nodeProps">
        <WorkflowNodeCard
          :id="nodeProps.id"
          :data="nodeProps.data"
          :selected="nodeProps.id === workflow.selectedNodeId.value"
          :get-field-policy="getFieldPolicy"
          :transcription-runtime-config="transcriptionRuntimeConfig"
          :input-file="workflow.inputFiles.value[nodeProps.id] || null"
          :input-preview-url="workflow.inputPreviews.value[nodeProps.id]?.url || ''"
          :input-preview-kind="workflow.inputPreviews.value[nodeProps.id]?.kind || 'video'"
          :input-meta="workflow.inputMetas.value[nodeProps.id] || null"
          :removable="workflow.canRemoveNode(nodeProps.id)"
          :zoom="viewport.zoom"
          :legacy="workflow.legacy.value"
          :runtime="runtime.nodeRuntime.value[nodeProps.id]"
          :chain-id="runtime.activeChainId.value"
          :output="runtime.outputs.value[nodeProps.id]"
          :resume-pending="workflow.resumePending"
          :resume-task="workflow.resumeTask"
          :output-summary="nodeProps.data.kind === 'output' ? outputSummary(nodeProps.id) : ''"
          :run-status-text="runStatusText"
          :on-file-change="(event) => workflow.onChainFileChange(event, nodeProps.id)"
          :on-remove="workflow.removeNode"
        />
      </template>
    </VueFlow>

    <div class="wf-island wf-actions">
      <button v-if="workflow.legacy.value" class="wf-tool-btn" type="button" @click="workflow.openChain('')">返回草稿</button>
      <template v-else>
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
            <button type="button" class="wf-menu-item" @click="onExportClick">导出工作流文件</button>
            <button type="button" class="wf-menu-item" @click="openImportPicker">导入工作流文件</button>
          </div>
        </div>

        <input ref="importInput" class="file-input-hidden" type="file" accept=".json,application/json" @change="onImportFileChange" />
      </template>
      <input ref="retryFileInput" class="file-input-hidden" type="file" aria-label="重新选择工作流文件"
        @change="onRetryFileChange" />
      <div v-if="!workflow.legacy.value || runAction === 'retry_failed' || runAction === 'rerun'"
        class="wf-menu-wrap wf-run-group" :class="{ 'is-split': canPickRerun }">
        <button type="button" class="wf-run-btn wf-run-main" :disabled="runDisabled"
          :title="runHint" @click="runWorkflow">
          <svg width="14" height="14" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">
            <path d="M3.5 2.7a1 1 0 0 1 1.52-.85l8.7 5.3a1 1 0 0 1 0 1.7l-8.7 5.3a1 1 0 0 1-1.52-.85z" />
          </svg>
          {{ loadingSubmit || workflow.retrying.value ? "提交中..." : runLabel }}
        </button>
        <button v-if="canPickRerun" type="button" class="wf-run-btn wf-run-toggle" :disabled="runDisabled"
          aria-label="更多运行方式" :aria-expanded="menuOpen === 'run'" @click="toggleMenu('run')">
          <svg width="14" height="14" viewBox="0 0 16 16" fill="none" aria-hidden="true">
            <path d="m4 6 4 4 4-4" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
        </button>
        <div v-if="canPickRerun && menuOpen === 'run'" class="wf-menu-popover wf-run-menu">
          <button type="button" class="wf-menu-item" :disabled="runDisabled" @click="runWorkflow('rerun')">从头重跑</button>
        </div>
      </div>
    </div>

    <div
      v-if="submitError || retryFeedback || workflow.syncError.value || workflow.statusError.value || workflow.graphNotice.value || submitWarnings || workflow.selectedEdge.value"
      class="wf-island wf-feedback"
      role="status"
    >
      <span v-if="workflow.syncError.value" class="wf-notice-err">{{ workflow.syncError.value }}</span>
      <span v-if="workflow.statusError.value && !drawerOpen" class="wf-notice-err">{{ workflow.statusError.value }}</span>
      <span v-if="submitError" class="wf-notice-err">{{ submitError }}</span>
      <span v-if="retryFeedback" class="wf-notice-err">{{ retryFeedback }}</span>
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
        <span class="wf-status-label"><span class="wf-indicator" aria-hidden="true">●</span> {{ runStatusText }}</span>
        <span class="wf-stats">
          节点 {{ workflow.nodes.value.length }} · 连线 {{ workflow.edges.value.length }}
        </span>
        <svg width="14" height="14" viewBox="0 0 16 16" fill="none" aria-hidden="true">
          <path d="m3 10 5-5 5 5" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
        </svg>
      </button>
      <section v-show="drawerOpen" id="wf-status-drawer" class="wf-island wf-drawer" aria-label="查询任务">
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

import { TRANSCRIPTION_LITE } from "../../../constants/edition";
import { WORKFLOW_TEMPLATES } from "../../../composables/workbench/useWorkflowGraph";
import { statusText } from "../../../composables/workbench/statusViewBuilders";
import WorkflowNodeCard from "./WorkflowNodeCard.vue";

const props = defineProps({
  workflow: { type: Object, required: true },
  getFieldPolicy: { type: Function, required: true },
  transcriptionRuntimeConfig: { type: Object, default: null },
  loadingSubmit: { type: Boolean, required: true },
  submitError: { type: String, required: true },
  submitWarnings: { type: String, required: true },
  submitTask: { type: Function, required: true },
});

const { runtime } = props.workflow;
const initialViewport = props.workflow.viewport.value ?? undefined;
const vLocalizeControls = {
  mounted(element) {
    const labels = { zoomin: "放大", zoomout: "缩小", fitview: "适应画布", interactive: "锁定或解锁画布" };
    for (const [key, label] of Object.entries(labels)) {
      const button = element.querySelector(`.vue-flow__controls-${key}`);
      button?.setAttribute("title", label);
      button?.setAttribute("aria-label", label);
    }
  },
};
const nodeOptions = [
  { kind: "input", label: "输入媒体" },
  { kind: "enhance", label: "超分增强" },
  { kind: "transcribe", label: "转录与翻译" },
  { kind: "condition", label: "条件判断" },
  { kind: "gate", label: "人工确认" },
  { kind: "output", label: "输出产物" },
];
if (!TRANSCRIPTION_LITE) nodeOptions.splice(3, 0, { kind: "convert", label: "格式转换" });

const importInput = ref(null);
const retryFileInput = ref(null);
const menuOpen = ref(null);
const drawerOpen = ref(false);
const { bound, runAction, retrying, retryError } = props.workflow;
const canPickRerun = computed(() => runAction.value === "retry_failed" && runtime.runActions.value?.rerun?.available);
const runDisabled = computed(() => props.loadingSubmit || retrying.value || Boolean(bound.value && runtime.isActive.value));
const runLabel = computed(() => {
  if (bound.value && runtime.isActive.value) return "运行中...";
  return ({
    retry_failed: "从失败处重试", rerun: "从头重跑", select_file: "重新选择文件", run: "运行工作流",
  })[runAction.value];
});
const runHint = computed(() => {
  if (!bound.value) return "";
  if (runAction.value === "retry_failed") return "复用已完成的上游产物，从失败步骤重新运行受影响的分支";
  if (runAction.value === "rerun") return runtime.runActions.value?.retry_failed?.reason || "";
  return runtime.runActions.value?.rerun?.reason || "";
});
const retryFeedback = computed(() => bound.value && (retryError.value ||
  (runAction.value === "select_file" ? runHint.value : "")));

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

const onRetryFileChange = (event) => {
  if (event.target.files?.length) {
    const missing = props.workflow.nodes.value.find(
      (n) => n.data?.kind === "input" && !props.workflow.inputFiles.value[n.id]
    );
    props.workflow.onChainFileChange(event, missing?.id || "");
  }
  event.target.value = "";
};

const runWorkflow = async (mode) => {
  if (runDisabled.value) return;
  drawerOpen.value = false;
  menuOpen.value = null;
  const action = mode === "rerun" ? mode : runAction.value;
  if (action === "select_file") retryFileInput.value?.click();
  else if (action === "run") await props.submitTask();
  else await props.workflow.retryRun(action);
};

const { fitView, setViewport, viewport } = useVueFlow();
const restoreViewport = () => {
  if (initialViewport) setViewport(initialViewport);
};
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
  props.workflow.graphNotice.value = "已导出工作流文件。";
};

const onImportFileChange = async (event) => {
  const file = event?.target?.files?.[0];
  if (!file) return;
  const text = await file.text();
  if (props.workflow.importJson(text)) {
    const view = props.workflow.viewport.value;
    fitPending.value = !view;
    if (view) setViewport(view);
  }
  event.target.value = "";
};

const describeUpstream = (node) => {
  const kind = node?.data?.kind;
  if (kind === "transcribe") {
    const mode = node.data?.state?.transcribeForm?.transcribeMode;
    if (mode === "subtitled_video") return "带软字幕视频";
    if (mode === "subtitle_and_video_zip") return "字幕 + 视频压缩包";
    return "字幕与文本压缩包";
  }
  if (kind === "enhance") return "超分增强媒体";
  if (kind === "convert") return "格式转换产物";
  return "原始媒体";
};

const outputSummary = (id) => {
  const output = runtime.outputs.value[id];
  const incoming = props.workflow.edges.value.filter((e) => e.target === id);
  const nodes = new Map(props.workflow.nodes.value.map((n) => [n.id, n]));
  const labels = incoming
    .filter((edge) => !output || output.task_ids.includes(runtime.nodeRuntime.value[edge.source]?.taskId))
    .map((edge) => nodes.get(edge.source)).filter(Boolean).map(describeUpstream);
  const summary = [...new Set(labels)].join("、");
  if (output) return output.result_count ? `${output.result_count} 件 · ${summary}` : "暂无可下载产物";
  return summary || "未连接上游节点";
};

const runStatusText = computed(() => {
  const batch = runtime.batch.value;
  if (!batch) return "就绪";
  const text = batch.status === "PROCESSING"
    ? `处理中 ${Math.round(batch.progress ?? 0)}%`
    : statusText(batch.status);
  return `${runtime.activeChainId.value} · ${text}`;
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

.wf-run-group {
  display: flex;
}

.wf-run-group.is-split .wf-run-main {
  border-start-end-radius: 0;
  border-end-end-radius: 0;
}

.wf-run-btn.wf-run-toggle {
  border-start-start-radius: 0;
  border-end-start-radius: 0;
  border-inline-start: 1px solid color-mix(in srgb, currentColor 32%, transparent);
  padding-inline: 7px;
}

.wf-menu-popover.wf-run-menu {
  left: auto;
  right: 0;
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

.wf-indicator {
  color: var(--accent);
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
