<template>
  <div class="panel wf-studio">
    <div class="wf-toolbar">
      <div class="wf-toolbar-group">
        <h2>工作流画布</h2>
        <span class="wf-pill">{{ TRANSCRIPTION_LITE ? "RK3588 NPU" : "NVIDIA GPU" }}</span>
      </div>

      <div class="wf-toolbar-group wf-toolbar-actions">
        <button type="button" class="secondary wf-tool-btn" @click="workflow.addNode('enhance')">+ 超分</button>
        <button type="button" class="secondary wf-tool-btn" @click="workflow.addNode('transcribe')">+ 转录</button>
        <button
          v-if="!TRANSCRIPTION_LITE"
          type="button"
          class="secondary wf-tool-btn"
          @click="workflow.addNode('convert')"
        >
          + 转换
        </button>

        <button type="button" class="secondary wf-tool-btn" @click="workflow.addNode('condition')">+ 判断</button>
        <button type="button" class="secondary wf-tool-btn" @click="workflow.addNode('gate')">+ 确认</button>

        <div class="wf-menu-wrap">
          <button
            type="button"
            class="secondary wf-tool-btn"
            :aria-expanded="menuOpen"
            @click.stop="menuOpen = !menuOpen"
          >
            更多 ▾
          </button>

          <div v-if="menuOpen" class="wf-menu-popover" @click.stop>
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

        <button type="button" class="wf-run-btn" :disabled="loadingSubmit" @click="submitTask">
          {{ loadingSubmit ? "提交中..." : "运行工作流" }}
        </button>
      </div>
    </div>

    <div class="wf-canvas-wrap" @click="menuOpen = false">
      <VueFlow
        v-model:nodes="workflow.nodes.value"
        v-model:edges="workflow.edges.value"
        :fit-view-on-init="true"
        :min-zoom="0.35"
        :max-zoom="1.8"
        class="wf-vue-flow"
        @connect="workflow.onConnect"
        @node-click="onNodeClick"
        @edge-click="onEdgeClick"
        @pane-click="onPaneClick"
      >
        <Background :gap="22" pattern-color="rgba(244, 239, 231, 0.14)" />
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

      <div v-if="workflow.selectedEdge.value" class="wf-edge-pill">
        <span>已选中连线</span>
        <button
          type="button"
          class="secondary wf-mini-btn"
          @click.stop="workflow.removeEdge(workflow.selectedEdge.value.id)"
        >
          删除连线
        </button>
      </div>
    </div>

    <div class="wf-footer">
      <span class="notice">
        节点 {{ workflow.nodes.value.length }} · 连线 {{ workflow.edges.value.length }}
      </span>
      <span v-if="workflow.graphNotice.value" class="notice wf-notice-warn">{{ workflow.graphNotice.value }}</span>
      <span v-if="submitError" class="notice wf-notice-err">{{ submitError }}</span>
      <span v-if="submitWarnings" class="notice">{{ submitWarnings }}</span>
    </div>
  </div>
</template>

<script setup>
import { computed, nextTick, onMounted, onUnmounted, ref } from "vue";
import { VueFlow, useVueFlow } from "@vue-flow/core";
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
  status: { type: Object, default: null },
});

const importInput = ref(null);
const menuOpen = ref(false);
const { fitView } = useVueFlow();

const scheduleFitView = () => {
  nextTick(() => {
    requestAnimationFrame(() => {
      fitView({ padding: 0.16, duration: 200 });
    });
  });
};

const closeMenu = () => {
  menuOpen.value = false;
};

onMounted(() => {
  window.addEventListener("click", closeMenu);
});

onUnmounted(() => {
  window.removeEventListener("click", closeMenu);
});

const onNodeClick = ({ node }) => {
  menuOpen.value = false;
  props.workflow.selectedNodeId.value = node?.id || "";
  props.workflow.selectedEdgeId.value = "";
};

const onEdgeClick = ({ edge }) => {
  menuOpen.value = false;
  props.workflow.selectedEdgeId.value = edge?.id || "";
  props.workflow.selectedNodeId.value = "";
};

const onPaneClick = () => {
  menuOpen.value = false;
  props.workflow.selectedEdgeId.value = "";
};

const selectTemplate = (templateId) => {
  props.workflow.applyTemplate(templateId);
  menuOpen.value = false;
  scheduleFitView();
};

const runAutoLayout = () => {
  props.workflow.autoLayout();
  menuOpen.value = false;
  scheduleFitView();
};

const openImportPicker = () => {
  menuOpen.value = false;
  importInput.value?.click();
};

const onExportClick = () => {
  menuOpen.value = false;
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
  props.workflow.importJson(text);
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
  if (st === "PROCESSING") return `处理中 ${props.status?.progress ?? 0}%`;
  if (st === "COMPLETED") return "已完成";
  if (st === "FAILED") return "失败";
  if (st === "PENDING") return "排队中";
  return statusText(st);
});
</script>

<style scoped>
.wf-studio {
  grid-column: 1 / -1;
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 14px 16px;
}

.wf-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.wf-toolbar-group {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.wf-pill {
  font-size: 11px;
  padding: 3px 9px;
  border-radius: 999px;
  border: 1px solid color-mix(in srgb, var(--accent) 45%, var(--border));
  color: var(--text-strong);
  background: color-mix(in srgb, var(--accent) 16%, transparent);
}

.wf-tool-btn {
  padding: 6px 11px;
  font-size: 12px;
}

.wf-run-btn {
  padding: 7px 16px;
  font-size: 13px;
}

.wf-menu-wrap {
  position: relative;
}

.wf-menu-popover {
  position: absolute;
  top: calc(100% + 6px);
  right: 0;
  z-index: 40;
  min-width: 210px;
  padding: 6px;
  border-radius: 10px;
  border: 1px solid var(--border);
  background: var(--surface);
  box-shadow: 0 14px 32px rgba(0, 0, 0, 0.38);
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.wf-menu-section-title {
  padding: 5px 8px 3px;
  font-size: 10px;
  letter-spacing: 0.06em;
  color: var(--text-muted);
  text-transform: uppercase;
}

.wf-menu-item {
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 7px 9px;
  border: none;
  border-radius: 7px;
  background: transparent;
  color: var(--text);
  font-size: 12px;
  text-align: left;
  cursor: pointer;
}

.wf-menu-item:hover {
  background: var(--surface-strong);
}

.wf-menu-item.is-active {
  color: var(--accent);
  font-weight: 600;
}

.wf-menu-check {
  font-size: 11px;
}

.wf-menu-divider {
  height: 1px;
  background: var(--border);
  margin: 4px 2px;
}

.wf-canvas-wrap {
  width: 100%;
  height: calc(100vh - 190px);
  min-height: 600px;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: color-mix(in srgb, var(--bg) 92%, #000000);
  overflow: hidden;
  position: relative;
}

.wf-vue-flow {
  width: 100%;
  height: 100%;
}

.wf-edge-pill {
  position: absolute;
  left: 50%;
  bottom: 14px;
  transform: translateX(-50%);
  z-index: 20;
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 6px 12px;
  border-radius: 999px;
  border: 1px solid var(--border);
  background: var(--surface);
  box-shadow: 0 8px 22px rgba(0, 0, 0, 0.35);
  font-size: 12px;
}

.wf-mini-btn {
  padding: 4px 9px;
  font-size: 11px;
}

.wf-footer {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
  justify-content: space-between;
}

.wf-notice-warn {
  color: var(--accent);
}

.wf-notice-err {
  color: var(--accent-2);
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
  box-shadow: 0 6px 18px rgba(0, 0, 0, 0.25);
  border: 1px solid var(--border);
  border-radius: 8px;
  overflow: hidden;
}

:deep(.vue-flow__controls-button) {
  background: var(--surface);
  color: var(--text);
  border-bottom: 1px solid var(--border);
}

:deep(.vue-flow__controls-button:hover) {
  background: var(--surface-strong);
}

:deep(.vue-flow__controls-button svg) {
  fill: currentColor;
}

@media (max-width: 900px) {
  .wf-canvas-wrap {
    height: 520px;
    min-height: 460px;
  }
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
</style>
