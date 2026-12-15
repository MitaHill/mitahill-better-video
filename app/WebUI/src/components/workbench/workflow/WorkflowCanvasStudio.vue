<template>
  <div class="panel wf-studio">
    <div class="wf-toolbar">
      <div class="wf-toolbar-group">
        <h2>可视化工作流</h2>
        <span class="wf-pill">{{ TRANSCRIPTION_LITE ? "NanoPi M6 · RK3588 NPU" : "标准版 · NVIDIA GPU" }}</span>
      </div>

      <div class="wf-toolbar-group wf-toolbar-actions">
        <button type="button" class="secondary wf-tool-btn" @click="workflow.addNode('enhance')">+ 超分增强</button>
        <button type="button" class="secondary wf-tool-btn" @click="workflow.addNode('transcribe')">+ 转录翻译</button>
        <button
          v-if="!TRANSCRIPTION_LITE"
          type="button"
          class="secondary wf-tool-btn"
          @click="workflow.addNode('convert')"
        >
          + 格式转换
        </button>

        <select
          class="wf-template-select"
          :value="workflow.activeTemplate.value"
          aria-label="预设模板"
          @change="onTemplateSelect"
        >
          <option v-for="tpl in WORKFLOW_TEMPLATES" :key="tpl.id" :value="tpl.id">
            模板：{{ tpl.label }}
          </option>
        </select>

        <button type="button" class="secondary wf-tool-btn" @click="workflow.autoLayout()">自动排版</button>
        <button type="button" class="secondary wf-tool-btn" @click="onExportClick">导出 JSON</button>
        <button type="button" class="secondary wf-tool-btn" @click="openImportPicker">导入 JSON</button>
        <input ref="importInput" class="file-input-hidden" type="file" accept=".json,application/json" @change="onImportFileChange" />

        <button type="button" class="wf-run-btn" :disabled="loadingSubmit" @click="submitTask">
          {{ loadingSubmit ? "提交中..." : "运行工作流" }}
        </button>
      </div>
    </div>

    <div class="wf-workspace">
      <div class="wf-canvas-wrap">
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
      </div>

      <aside class="wf-inspector">
        <div class="wf-inspector-head">
          <strong>{{ inspectorTitle }}</strong>
          <button
            v-if="workflow.selectedEdge.value"
            type="button"
            class="secondary wf-mini-btn"
            @click="workflow.removeEdge(workflow.selectedEdge.value.id)"
          >
            删除此连线
          </button>
          <button
            v-else-if="workflow.selectedNode.value && !['input', 'output'].includes(workflow.selectedNode.value.data?.kind)"
            type="button"
            class="secondary wf-mini-btn"
            @click="workflow.removeNode(workflow.selectedNode.value.id)"
          >
            删除节点
          </button>
        </div>

        <div class="wf-inspector-body">
          <template v-if="workflow.selectedEdge.value">
            <p class="notice">
              已选中连线：<code>{{ workflow.selectedEdge.value.source }}</code> → <code>{{ workflow.selectedEdge.value.target }}</code>
            </p>
            <p class="notice" style="margin-top: 8px;">
              点击上方“删除此连线”可断开该连接，然后从节点右侧端口拖拽到新的目标端口重新连接。
            </p>
          </template>

          <template v-else-if="!workflow.selectedNode.value">
            <p class="notice">在左侧画布中点击任意节点即可编辑参数；从节点右侧圆点拖拽到下游左侧圆点即可连线。</p>
          </template>

          <template v-else-if="workflow.selectedNode.value.data?.kind === 'input'">
            <div class="param-section">
              <div class="param-title">输入媒体文件</div>
              <p class="notice" style="margin-bottom: 10px;">
                同一个媒体文件可连接到多个处理节点，每个后续节点接收其上游产物。
              </p>
              <button type="button" class="secondary" @click="openInspectorFilePicker">
                {{ workflow.inputFile.value ? "重新选择文件" : "选择本地媒体文件" }}
              </button>
              <input ref="inspectorFileInput" class="file-input-hidden" type="file" @change="workflow.onChainFileChange" />
              <p v-if="workflow.inputFile.value" class="notice" style="margin-top: 10px;">
                当前文件：<strong>{{ workflow.inputFile.value.name }}</strong>
              </p>
            </div>
          </template>

          <template v-else-if="workflow.selectedNode.value.data?.kind === 'enhance'">
            <EnhanceVisualSection
              :enhance-form="workflow.selectedNode.value.data.state.enhanceForm"
              :get-field-policy="getFieldPolicy"
            />
            <EnhanceEncodeSection
              :enhance-form="workflow.selectedNode.value.data.state.enhanceForm"
              :get-field-policy="getFieldPolicy"
            />
          </template>

          <template v-else-if="workflow.selectedNode.value.data?.kind === 'transcribe'">
            <TranscribeBaseSection
              :transcribe-form="workflow.selectedNode.value.data.state.transcribeForm"
              :get-field-policy="getFieldPolicy"
              :runtime-config="transcriptionRuntimeConfig"
              :show-source-picker="false"
            />
            <TranscribeTranslationSection
              :transcribe-form="workflow.selectedNode.value.data.state.transcribeForm"
              :get-field-policy="getFieldPolicy"
              :runtime-config="transcriptionRuntimeConfig"
            />
            <TranscribeAdvancedSection
              :transcribe-form="workflow.selectedNode.value.data.state.transcribeForm"
              :get-field-policy="getFieldPolicy"
            />
          </template>

          <template v-else-if="workflow.selectedNode.value.data?.kind === 'convert'">
            <ConvertBaseSection
              :convert-form="workflow.selectedNode.value.data.state.convertForm"
              :get-field-policy="getFieldPolicy"
              :show-source-picker="false"
            />
            <ConvertVideoSection
              :convert-form="workflow.selectedNode.value.data.state.convertForm"
              :get-field-policy="getFieldPolicy"
            />
            <ConvertExportFramesSection
              v-if="workflow.selectedNode.value.data.state.convertForm.convertMode === 'export_frames'"
              :convert-form="workflow.selectedNode.value.data.state.convertForm"
              :get-field-policy="getFieldPolicy"
            />
          </template>

          <template v-else-if="workflow.selectedNode.value.data?.kind === 'output'">
            <div class="param-section">
              <div class="param-title">工作流输出摘要</div>
              <p class="notice">最终产物：<strong>{{ outputSummary }}</strong></p>
              <p class="notice" style="margin-top: 8px;">运行状态：<strong>{{ runStatusText }}</strong></p>
              <p class="notice" style="margin-top: 8px;">
                提交后可在下方「任务状态」面板查看实时进度、对比预览图并下载最终结果。
              </p>
            </div>
          </template>
        </div>
      </aside>
    </div>

    <div class="wf-footer">
      <span class="notice">
        节点 {{ workflow.nodes.value.length }} · 连线 {{ workflow.edges.value.length }} · 拖拽节点调整布局，拖拽端口圆点建立连接
      </span>
      <span v-if="workflow.graphNotice.value" class="notice wf-notice-warn">{{ workflow.graphNotice.value }}</span>
      <span v-if="submitError" class="notice wf-notice-err">{{ submitError }}</span>
      <span v-if="submitWarnings" class="notice">{{ submitWarnings }}</span>
    </div>
  </div>
</template>

<script setup>
import { computed, ref } from "vue";
import { VueFlow } from "@vue-flow/core";
import { Background } from "@vue-flow/background";
import { Controls } from "@vue-flow/controls";
import "@vue-flow/core/dist/style.css";
import "@vue-flow/core/dist/theme-default.css";
import "@vue-flow/controls/dist/style.css";

import { TRANSCRIPTION_LITE } from "../../../constants/edition";
import { WORKFLOW_TEMPLATES } from "../../../composables/workbench/useWorkflowGraph";
import WorkflowNodeCard from "./WorkflowNodeCard.vue";
import ConvertBaseSection from "../convert/ConvertBaseSection.vue";
import ConvertExportFramesSection from "../convert/ConvertExportFramesSection.vue";
import ConvertVideoSection from "../convert/ConvertVideoSection.vue";
import EnhanceEncodeSection from "../enhance/EnhanceEncodeSection.vue";
import EnhanceVisualSection from "../enhance/EnhanceVisualSection.vue";
import TranscribeAdvancedSection from "../transcribe/TranscribeAdvancedSection.vue";
import TranscribeBaseSection from "../transcribe/TranscribeBaseSection.vue";
import TranscribeTranslationSection from "../transcribe/TranscribeTranslationSection.vue";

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
const inspectorFileInput = ref(null);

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

const onTemplateSelect = (event) => {
  props.workflow.applyTemplate(event.target.value);
};

const openImportPicker = () => {
  importInput.value?.click();
};

const openInspectorFilePicker = () => {
  inspectorFileInput.value?.click();
};

const onExportClick = () => {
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

const inspectorTitle = computed(() => {
  if (props.workflow.selectedEdge.value) return "连线属性";
  const kind = props.workflow.selectedNode.value?.data?.kind;
  if (kind === "input") return "节点属性 · 输入媒体";
  if (kind === "enhance") return "节点属性 · 超分增强";
  if (kind === "transcribe") return "节点属性 · 转录翻译";
  if (kind === "convert") return "节点属性 · 格式转换";
  if (kind === "output") return "节点属性 · 输出产物";
  return "节点属性";
});

const outputName = (node) => {
  const kind = node.data?.kind;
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
  const nodes = props.workflow.nodes.value;
  const outNode = nodes.find((n) => n.data?.kind === "output");
  if (!outNode) return "无输出节点";
  const sources = new Set(
    props.workflow.edges.value.filter((edge) => edge.target === outNode.id).map((edge) => edge.source)
  );
  return nodes.filter((node) => sources.has(node.id)).map(outputName).join("、") || "未连接上游节点";
});

const runStatusText = computed(() => {
  const st = String(props.status?.status || "").toUpperCase();
  if (!st) return "就绪";
  if (st === "PROCESSING") return `处理中 ${props.status?.progress ?? 0}%`;
  if (st === "COMPLETED") return "已完成";
  if (st === "FAILED") return "失败";
  if (st === "PENDING") return "排队中";
  return st;
});
</script>

<style scoped>
.wf-studio {
  grid-column: 1 / -1;
  display: flex;
  flex-direction: column;
  gap: 12px;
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
  padding: 7px 11px;
  font-size: 12px;
}

.wf-template-select {
  width: auto;
  min-width: 150px;
  padding: 7px 10px;
  font-size: 12px;
}

.wf-run-btn {
  padding: 8px 16px;
  font-size: 13px;
}

.wf-workspace {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 340px;
  gap: 12px;
  min-height: 520px;
}

.wf-canvas-wrap {
  border: 1px solid var(--border);
  border-radius: 12px;
  background: color-mix(in srgb, var(--bg) 92%, #000000);
  overflow: hidden;
  min-height: 520px;
  position: relative;
}

.wf-vue-flow {
  width: 100%;
  height: 100%;
  min-height: 520px;
}

.wf-inspector {
  border: 1px solid var(--border);
  border-radius: 12px;
  background: color-mix(in srgb, var(--surface) 92%, transparent);
  display: flex;
  flex-direction: column;
  max-height: 560px;
  overflow: hidden;
}

.wf-inspector-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 11px 14px;
  border-bottom: 1px solid var(--border);
  font-size: 13px;
}

.wf-inspector-body {
  padding: 12px 14px;
  overflow-y: auto;
  flex: 1;
}

.wf-mini-btn {
  padding: 4px 8px;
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

@media (max-width: 1040px) {
  .wf-workspace {
    grid-template-columns: 1fr;
  }
  .wf-canvas-wrap,
  .wf-vue-flow {
    min-height: 420px;
  }
  .wf-inspector {
    max-height: none;
  }
}
</style>
