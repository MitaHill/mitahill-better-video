<template>
  <div
    class="wf-node"
    :style="{ '--wf-handle-hit': `clamp(24px, ${28 / zoom}px, 36px)` }"
    :class="[`wf-node--${kind}`, { 'is-selected': selected, 'is-skipped': runtime?.status === 'SKIPPED' }]"
  >
    <Handle
      v-if="!legacy && hasInput"
      type="target"
      :position="Position.Left"
      class="wf-handle wf-handle--in nodrag nopan nowheel"
    />

    <div class="wf-node-header">
      <div class="wf-node-title-group">
        <span v-if="runtime" class="wf-node-badge">{{ statusText(runtime.status) }}</span>
        <strong class="wf-node-title">{{ titleText }}</strong>
      </div>
      <button
        v-if="!legacy && removable"
        type="button"
        class="wf-node-remove nodrag nopan nowheel"
        title="删除节点"
        @click.stop="onRemove(id)"
      >
        ×
      </button>
    </div>

    <div v-if="!legacy" class="wf-node-body">
      <template v-if="kind === 'input'">
        <div class="wf-media-box nodrag nopan nowheel" @click.stop="openPicker">
          <img
            v-if="inputFile && inputPreviewKind === 'image' && inputPreviewUrl"
            :src="inputPreviewUrl"
            alt="输入预览"
            class="wf-media-thumb"
          />
          <video
            v-else-if="inputFile && inputPreviewKind === 'video' && inputPreviewUrl"
            :src="inputPreviewUrl"
            class="wf-media-thumb"
            muted
            playsinline
            preload="metadata"
          />
          <div v-else-if="inputFile" class="wf-media-placeholder">
            <span>音频文件</span>
          </div>
          <div v-else class="wf-media-placeholder">
            <span>{{ inputMeta ? "再次运行前请重新选择文件" : "点击选择视频 / 图片 / 音频" }}</span>
          </div>
        </div>
        <div class="wf-node-meta">
          <span class="wf-filename" :title="inputMeta?.name || ''">
            {{ inputMeta?.name || "未选择输入文件" }}
          </span>
          <button type="button" class="secondary wf-mini-btn nodrag nopan nowheel" @click.stop="openPicker">
            {{ inputFile ? "更换" : "选择" }}
          </button>
        </div>
        <input ref="fileInput" class="file-input-hidden nodrag nopan nowheel" type="file" @change="onFileChange" />
      </template>

      <template v-else-if="kind === 'enhance' && enhanceForm">
        <div class="wf-form nodrag nopan nowheel">
          <label class="wf-field">
            <span>模型</span>
            <select v-model="enhanceForm.modelName" :disabled="enhancePolicy.isDisabled('modelName')">
              <option v-if="!enhanceModelOptions.some(item => item.value === enhanceForm.modelName)"
                :value="enhanceForm.modelName" disabled>{{ enhanceModelLabel(enhanceForm.modelName) }}（不可用）</option>
              <option v-for="item in enhanceModelOptions" :key="item.value" :value="item.value">
                {{ item.label }}
              </option>
            </select>
          </label>

          <label class="wf-field">
            <span class="wf-field-row">
              <span>放大倍率</span>
              <strong>{{ enhanceForm.upscale }} 倍</strong>
            </span>
            <input
              v-model.number="enhanceForm.upscale"
              type="range"
              :min="enhancePolicy.numMin('upscale', 2)"
              :max="enhancePolicy.numMax('upscale', 4)"
              :step="enhancePolicy.numStep('upscale', 1)"
              :disabled="enhancePolicy.isDisabled('upscale')"
            />
          </label>

          <label class="wf-field">
            <span>输出编码</span>
            <select
              v-model="enhanceForm.outputCodec"
              :disabled="enhancePolicy.isDisabled('outputCodec') || enhanceCodecOptions.length === 0"
            >
              <option v-if="enhanceCodecOptions.length === 0" value="">无可用硬件编码器</option>
              <option v-if="enhanceForm.outputCodec && !enhanceCodecOptions.some(item => item.value === enhanceForm.outputCodec)"
                :value="enhanceForm.outputCodec" disabled>{{ codecLabel(enhanceForm.outputCodec) }}（不可用）</option>
              <option v-for="item in enhanceCodecOptions" :key="item.value" :value="item.value">
                {{ item.label }}
              </option>
            </select>
          </label>

          <label class="wf-field">
            <span class="wf-field-row">
              <span>编码质量</span>
              <strong>{{ enhanceForm.crf }}</strong>
            </span>
            <input
              v-model.number="enhanceForm.crf"
              type="range"
              :min="enhancePolicy.numMin('crf', 10)"
              :max="enhancePolicy.numMax('crf', 30)"
              :step="enhancePolicy.numStep('crf', 1)"
              :disabled="enhancePolicy.isDisabled('crf')"
            />
          </label>

          <details class="wf-advanced">
            <summary>更多参数</summary>
            <div class="wf-advanced-body">
              <label v-if="!TRANSCRIPTION_LITE" class="wf-field">
                <span class="wf-field-row">
                  <span>切片大小</span>
                  <strong>{{ enhanceForm.tile }}</strong>
                </span>
                <input
                  v-model.number="enhanceForm.tile"
                  type="range"
                  :min="enhancePolicy.numMin('tile', 64)"
                  :max="enhancePolicy.numMax('tile', 512)"
                  :step="enhancePolicy.numStep('tile', 64)"
                  :disabled="enhancePolicy.isDisabled('tile')"
                />
              </label>
              <label v-if="!TRANSCRIPTION_LITE && enhanceForm.modelName.includes('general')" class="wf-field">
                <span class="wf-field-row">
                  <span>降噪强度</span>
                  <strong>{{ Number(enhanceForm.denoise || 0).toFixed(2) }}</strong>
                </span>
                <input
                  v-model.number="enhanceForm.denoise"
                  type="range"
                  :min="enhancePolicy.numMin('denoise', 0)"
                  :max="enhancePolicy.numMax('denoise', 1)"
                  :step="enhancePolicy.numStep('denoise', 0.05)"
                  :disabled="enhancePolicy.isDisabled('denoise')"
                />
              </label>
              <label class="wf-field">
                <span>失败重试次数（0–3）</span>
                <input v-model.number="data.state.maxRetries" type="number" min="0" max="3" step="1" @blur="normalizeRetries" />
              </label>
            </div>
          </details>

          <div class="wf-preview-grid">
            <div class="wf-preview-item">
              <span class="wf-preview-label">原始预览</span>
              <a
                v-if="enhancePreview.original"
                class="wf-preview-frame is-ready"
                :href="enhancePreview.original"
                target="_blank"
                rel="noopener"
                title="点击查看原图"
                @click.stop
              >
                <img :key="enhancePreview.originalKey" :src="enhancePreview.original" alt="原始预览" />
              </a>
              <div v-else class="wf-preview-frame">
                <span class="wf-preview-empty">未生成</span>
              </div>
            </div>
            <div class="wf-preview-item">
              <span class="wf-preview-label">超分后</span>
              <a
                v-if="enhancePreview.upscaled"
                class="wf-preview-frame is-ready"
                :href="enhancePreview.upscaled"
                target="_blank"
                rel="noopener"
                title="点击查看超分后预览"
                @click.stop
              >
                <img :key="enhancePreview.upscaledKey" :src="enhancePreview.upscaled" alt="超分后" />
              </a>
              <div v-else class="wf-preview-frame">
                <span class="wf-preview-empty">未生成</span>
              </div>
            </div>
          </div>
        </div>
      </template>

      <template v-else-if="kind === 'transcribe' && transcribeForm">
        <div class="wf-form nodrag nopan nowheel">
          <label class="wf-field">
            <span>转录引擎</span>
            <select v-model="transcribeForm.transcriptionBackend" :disabled="transcribePolicy.isDisabled('transcriptionBackend')">
              <option value="whisper">Whisper</option>
              <option value="elevenlabs">ElevenLabs</option>
            </select>
          </label>

          <label v-if="transcribeForm.transcriptionBackend === 'whisper'" class="wf-field">
            <span>识别模型</span>
            <select
              v-model="transcribeForm.whisperModel"
              :disabled="transcribePolicy.isDisabled('whisperModel') || installedWhisperModels.length === 0"
            >
              <option v-if="installedWhisperModels.length === 0" value="">请先在管理中心下载模型</option>
              <option v-if="transcribeForm.whisperModel && !installedWhisperModels.includes(transcribeForm.whisperModel)"
                :value="transcribeForm.whisperModel" disabled>
                {{ whisperModelLabel(transcribeForm.whisperModel) }}（未安装）
              </option>
              <option v-for="modelId in installedWhisperModels" :key="modelId" :value="modelId">
                {{ whisperModelLabel(modelId) }}
              </option>
            </select>
          </label>

          <label class="wf-field">
            <span>输出类型</span>
            <select v-model="transcribeForm.transcribeMode" :disabled="transcribePolicy.isDisabled('transcribeMode')">
              <option value="subtitle_zip">字幕与文本压缩包</option>
              <option value="subtitled_video">带软字幕视频</option>
              <option value="subtitle_and_video_zip">字幕 + 视频压缩包</option>
            </select>
          </label>

          <label class="wf-field">
            <span>翻译目标</span>
            <select
              v-model="transcribeForm.translateTo"
              :disabled="transcribePolicy.isDisabled('translateTo') || !translationEnabled"
            >
              <option value="">不翻译（仅原文）</option>
              <option v-for="item in targetLanguageOptions" :key="item.value" :value="item.value">
                {{ item.label }}
              </option>
            </select>
          </label>

          <details class="wf-advanced">
            <summary>更多参数</summary>
            <div class="wf-advanced-body">
              <div class="wf-grid-two">
                <label class="wf-field">
                  <span>字幕格式</span>
                  <select v-model="transcribeForm.subtitleFormat">
                    <option value="srt">通用字幕</option>
                    <option value="vtt">网页字幕</option>
                  </select>
                </label>
                <label class="wf-field">
                  <span>每行字符</span>
                  <input v-model.number="transcribeForm.maxLineChars" type="number" min="0" max="200" />
                </label>
              </div>
              <label class="wf-field">
                <span>源语言</span>
                <select v-model="transcribeForm.language">
                  <option v-for="item in sourceLanguageOptions" :key="item.value" :value="item.value">
                    {{ item.label }}
                  </option>
                </select>
              </label>
              <label class="wf-field">
                <span>失败重试次数（0–3）</span>
                <input v-model.number="data.state.maxRetries" type="number" min="0" max="3" step="1" @blur="normalizeRetries" />
              </label>
            </div>
          </details>
        </div>
      </template>

      <template v-else-if="kind === 'convert' && convertForm">
        <div class="wf-form nodrag nopan nowheel">
          <label class="wf-field">
            <span>转换模式</span>
            <select v-model="convertForm.convertMode">
              <option value="transcode">视频转码</option>
              <option value="export_frames">导出图片帧</option>
            </select>
          </label>
          <label class="wf-field">
            <span>目标容器</span>
            <select v-model="convertForm.outputFormat">
              <option v-for="format in ['preserve', 'mp4', 'mkv', 'mov']" :key="format" :value="format">
                {{ containerLabel(format) }}
              </option>
            </select>
          </label>
          <details class="wf-advanced">
            <summary>更多参数</summary>
            <div class="wf-advanced-body">
              <label class="wf-field">
                <span>失败重试次数（0–3）</span>
                <input v-model.number="data.state.maxRetries" type="number" min="0" max="3" step="1" @blur="normalizeRetries" />
              </label>
            </div>
          </details>
        </div>
      </template>

      <div v-else-if="kind === 'condition'" class="wf-form nodrag nopan nowheel">
        <label class="wf-field">
          <span>判断字段</span>
          <select :value="data.state.field" @change="changeConditionField($event.target.value)">
            <option v-for="(label, field) in CONDITION_FIELDS" :key="field" :value="field">{{ label }}</option>
          </select>
        </label>
        <div class="wf-grid-two">
          <label class="wf-field">
            <span>运算符</span>
            <select v-model="data.state.operator">
              <option v-for="(label, operator) in CONDITION_OPERATORS" :key="operator" :value="operator">{{ label }}</option>
            </select>
          </label>
          <label class="wf-field">
            <span>阈值</span>
            <select v-if="data.state.field === 'has_audio'" v-model="data.state.value">
              <option :value="true">有音轨</option>
              <option :value="false">无音轨</option>
            </select>
            <input v-else-if="numericCondition" v-model.number="data.state.value" type="number" step="any" />
            <input v-else v-model.trim="data.state.value" type="text" />
          </label>
        </div>
      </div>

      <div v-else-if="kind === 'gate'" class="wf-form nodrag nopan nowheel">
        <label class="wf-field">
          <span>确认备注（可选）</span>
          <input v-model="data.state.note" type="text" />
        </label>
        <span class="notice">到达此处后，工作流会暂停等待人工放行。</span>
      </div>

      <template v-else-if="kind === 'output'">
        <div class="wf-kv-list">
          <div class="wf-kv">
            <span>产物形态</span>
            <strong :title="outputSummary">{{ outputSummary }}</strong>
          </div>
          <div class="wf-kv">
            <span>状态</span>
            <strong>{{ runStatusText }}</strong>
          </div>
        </div>
      </template>
    </div>

    <div v-if="runtime" class="wf-runtime nodrag nopan nowheel">
      <template v-if="runtime.status === 'PROCESSING'">
        <div class="wf-kv">
          <span>{{ resolveStageLabel(runtime.stage, kind) || "处理中" }}</span>
          <strong>{{ runtime.progress }}%</strong>
        </div>
        <progress aria-label="节点进度" max="100" :value="runtime.progress" />
        <span v-if="runtime.unitTotal">{{ runtime.unitDone }} / {{ runtime.unitTotal }} {{ runtime.unitLabel }}</span>
      </template>
      <span v-if="runtime.retryCount">已重试 {{ runtime.retryCount }} / {{ runtime.maxRetries }} 次</span>
      <span v-if="runtime.status === 'FAILED'">{{ runtime.message || "处理失败" }}</span>
      <button
        v-if="kind === 'gate' && runtime.status === 'PAUSED'"
        class="wf-mini-btn nodrag nopan nowheel"
        type="button"
        :disabled="resumePending.has(runtime.taskId)"
        @click.stop="resumeTask(runtime.taskId)"
      >
        {{ resumePending.has(runtime.taskId) ? "放行中…" : "确认放行" }}
      </button>
      <template v-if="runtime.status === 'COMPLETED'">
        <strong v-if="kind === 'condition' && runtime.conditionResult != null">
          {{ runtime.conditionResult ? "条件成立" : "条件不成立" }}
        </strong>
        <a v-if="!['condition', 'gate'].includes(kind) && runtime.resultAvailable"
          class="nodrag nopan nowheel" :href="`/api/tasks/${encodeURIComponent(runtime.taskId)}/result`" @click.stop>
          下载结果
        </a>
      </template>
    </div>
    <div v-if="kind === 'output' && output?.result_available" class="wf-runtime nodrag nopan nowheel">
      <a class="nodrag nopan nowheel" :href="`/api/chains/${chainId}/outputs/${encodeURIComponent(id)}/result`" @click.stop>
        下载产物
      </a>
    </div>

    <Handle
      v-if="!legacy && hasOutput"
      type="source"
      :position="Position.Right"
      class="wf-handle wf-handle--out nodrag nopan nowheel"
    />
    <Handle
      v-for="port in legacy ? [] : branchPorts"
      :id="port"
      :key="port"
      type="source"
      :position="Position.Right"
      class="wf-handle nodrag nopan nowheel"
      :class="`wf-handle--${port}`"
    >
      <span class="wf-port-label">{{ PORT_LABELS[port] }}</span>
    </Handle>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, reactive, ref, watch } from "vue";
import { Handle, Position } from "@vue-flow/core";
import { TRANSCRIPTION_LITE } from "../../../constants/edition";
import {
  TRANSCRIPTION_LANGUAGE_OPTIONS,
  TRANSCRIPTION_TARGET_LANGUAGE_OPTIONS,
} from "../../../constants/transcriptionLanguages";
import {
  CONDITION_FIELDS,
  CONDITION_OPERATORS,
  NODE_KIND_META,
  NUMERIC_CONDITION_FIELDS,
  normalizeMaxRetries,
} from "../../../composables/workbench/workflowGraphCompiler";
import {
  statusText, resolveStageLabel, whisperModelLabel, enhanceModelLabel, codecLabel, containerLabel,
} from "../../../composables/workbench/statusViewBuilders";
import { useFieldPolicy } from "../../../composables/workbench/useFieldPolicy";

const props = defineProps({
  id: { type: String, required: true },
  data: { type: Object, required: true },
  selected: { type: Boolean, default: false },
  getFieldPolicy: { type: Function, required: true },
  transcriptionRuntimeConfig: { type: Object, default: null },
  inputMeta: { type: Object, default: null },
  zoom: { type: Number, default: 1 },
  legacy: Boolean,
  removable: { type: Boolean, default: null },
  runtime: { type: Object, default: null },
  chainId: { type: String, default: "" },
  output: { type: Object, default: null },
  resumePending: { type: Set, required: true },
  resumeTask: { type: Function, required: true },
  inputFile: { type: Object, default: null },
  inputPreviewUrl: { type: String, default: "" },
  inputPreviewKind: { type: String, default: "video" },
  outputSummary: { type: String, default: "等待连接上游节点" },
  runStatusText: { type: String, default: "就绪" },
  onFileChange: { type: Function, default: () => {} },
  onRemove: { type: Function, default: () => {} },
});

const fileInput = ref(null);
const kind = computed(() => props.data?.kind || "enhance");
const hasInput = computed(() => kind.value !== "input");
const hasOutput = computed(() => kind.value !== "output" && kind.value !== "condition");
const branchPorts = computed(() => NODE_KIND_META[kind.value]?.sourceHandles || []);
const PORT_LABELS = { true: "成立", false: "不成立", error: "失败兜底" };
const numericCondition = computed(() => NUMERIC_CONDITION_FIELDS.has(props.data.state?.field));

const normalizeRetries = () => {
  props.data.state.maxRetries = normalizeMaxRetries(props.data.state.maxRetries);
};

const changeConditionField = (field) => {
  props.data.state.field = field;
  props.data.state.operator = NUMERIC_CONDITION_FIELDS.has(field) ? "lt" : "eq";
  props.data.state.value = field === "has_audio" ? true : "";
};
const removable = computed(() =>
  props.removable !== null ? props.removable : (kind.value !== "input" && kind.value !== "output")
);

const enhanceForm = computed(() => props.data?.state?.enhanceForm || null);
const transcribeForm = computed(() => props.data?.state?.transcribeForm || null);
const convertForm = computed(() => props.data?.state?.convertForm || null);

const enhancePolicy = useFieldPolicy(props.getFieldPolicy, "enhance");
const transcribePolicy = useFieldPolicy(props.getFieldPolicy, "transcribe");

const ENHANCE_MODELS = TRANSCRIPTION_LITE
  ? ["realesr-general-x4v3", "realesr-general-x4v3-int8"]
  : ["realesrgan-x4plus", "realesrgan-x4plus-anime", "realesr-animevideov3", "realesr-general-x4v3", "real-hat-gan-x4"];

const enhanceModelOptions = computed(() =>
  enhancePolicy.allowed("modelName", ENHANCE_MODELS).map((value) => ({
    value,
    label: enhanceModelLabel(value),
  }))
);

const enhanceCodecOptions = computed(() =>
  enhancePolicy.allowed("outputCodec", enhanceForm.value?.outputCodecOptions || []).map((value) => ({
    value,
    label: codecLabel(value),
  }))
);

const installedWhisperModels = computed(() => {
  const list = props.transcriptionRuntimeConfig?.transcription?.installed_models;
  return Array.isArray(list) ? list : [];
});

const translationEnabled = computed(() => Boolean(props.transcriptionRuntimeConfig?.translation?.enabled));
const sourceLanguageOptions = TRANSCRIPTION_LANGUAGE_OPTIONS;
const targetLanguageOptions = TRANSCRIPTION_TARGET_LANGUAGE_OPTIONS;

const titleText = computed(() => {
  if (kind.value === "input") return "输入媒体";
  if (kind.value === "enhance") return "超分增强";
  if (kind.value === "transcribe") return "转录与翻译";
  if (kind.value === "convert") return "格式转换";
  return NODE_KIND_META[kind.value]?.label;
});

const openPicker = () => {
  fileInput.value?.click();
};

const PREVIEW_REFRESH_MS = 1800;
const enhancePreview = reactive({
  original: "",
  upscaled: "",
  originalKey: 0,
  upscaledKey: 0,
});
const previewSeq = { original: 0, upscaled: 0 };
let lastPreviewTaskId = "";
let lastPreviewFetchAt = 0;
let completedFetchedTaskId = "";
let previewTimer = null;

const clearPreviewTimer = () => {
  if (previewTimer) {
    clearTimeout(previewTimer);
    previewTimer = null;
  }
};

const resetEnhancePreview = () => {
  clearPreviewTimer();
  previewSeq.original += 1;
  previewSeq.upscaled += 1;
  enhancePreview.original = "";
  enhancePreview.upscaled = "";
  enhancePreview.originalKey = 0;
  enhancePreview.upscaledKey = 0;
  lastPreviewFetchAt = 0;
  completedFetchedTaskId = "";
};

const swapEnhancePreview = (slot, url, expectedTaskId) => {
  if (typeof Image !== "function") return;
  const seq = (previewSeq[slot] || 0) + 1;
  previewSeq[slot] = seq;
  const img = new Image();
  img.onload = () => {
    if (previewSeq[slot] !== seq || String(props.runtime?.taskId || "") !== expectedTaskId) return;
    enhancePreview[slot] = url;
    enhancePreview[`${slot}Key`] += 1;
  };
  img.src = url;
};

const fetchEnhancePreviews = (taskId) => {
  clearPreviewTimer();
  lastPreviewFetchAt = Date.now();
  const encoded = encodeURIComponent(taskId);
  const ts = lastPreviewFetchAt;
  swapEnhancePreview("original", `/api/tasks/${encoded}/preview/original?ts=${ts}`, taskId);
  swapEnhancePreview("upscaled", `/api/tasks/${encoded}/preview/upscaled?ts=${ts}`, taskId);
};

watch(
  () => [
    kind.value,
    String(props.runtime?.taskId || ""),
    String(props.runtime?.status || ""),
    Number(props.runtime?.progress || 0),
    Number(props.runtime?.unitDone || 0),
  ],
  ([nodeKind, taskId, taskStatus]) => {
    if (nodeKind !== "enhance" || !taskId) {
      if (lastPreviewTaskId || enhancePreview.original || enhancePreview.upscaled) {
        lastPreviewTaskId = "";
        resetEnhancePreview();
      }
      return;
    }

    if (taskId !== lastPreviewTaskId) {
      lastPreviewTaskId = taskId;
      resetEnhancePreview();
    }

    if (!["PROCESSING", "COMPLETED", "FAILED"].includes(taskStatus)) return;

    if (taskStatus === "COMPLETED" || taskStatus === "FAILED") {
      if (completedFetchedTaskId === `${taskId}:${taskStatus}`) return;
      completedFetchedTaskId = `${taskId}:${taskStatus}`;
      fetchEnhancePreviews(taskId);
      return;
    }

    const elapsed = Date.now() - lastPreviewFetchAt;
    if (lastPreviewFetchAt === 0 || elapsed >= PREVIEW_REFRESH_MS) {
      fetchEnhancePreviews(taskId);
    } else if (!previewTimer) {
      previewTimer = setTimeout(() => {
        previewTimer = null;
        if (kind.value === "enhance" && String(props.runtime?.taskId || "") === taskId) {
          fetchEnhancePreviews(taskId);
        }
      }, PREVIEW_REFRESH_MS - elapsed);
    }
  },
  { immediate: true }
);

onBeforeUnmount(() => {
  clearPreviewTimer();
});
</script>

<style scoped>
.wf-node {
  width: 278px;
  border-radius: 12px;
  background: var(--surface);
  border: 1.5px solid var(--border);
  box-shadow: 0 10px 26px rgba(0, 0, 0, 0.28);
  color: var(--text);
  font-size: 12px;
  transition: border-color 0.18s ease, box-shadow 0.18s ease;
}

.wf-node--input {
  width: 252px;
}

.wf-node--output {
  width: 224px;
}

.wf-node.is-selected {
  border-color: var(--accent);
  box-shadow: 0 0 0 2px color-mix(in srgb, var(--accent) 32%, transparent), 0 12px 30px rgba(0, 0, 0, 0.36);
}

.wf-node-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 12px;
  border-bottom: 1px solid var(--border);
  background: color-mix(in srgb, var(--surface-strong) 80%, transparent);
  border-radius: 10px 10px 0 0;
  cursor: grab;
}

.wf-node-title-group {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.wf-node-badge {
  font-size: 10px;
  letter-spacing: 0.08em;
  color: var(--accent);
  font-weight: 700;
}

.wf-node--input .wf-node-badge {
  color: #6cc5ff;
}

.wf-node--transcribe .wf-node-badge {
  color: #7de5b4;
}

.wf-node--output .wf-node-badge {
  color: #f6b26b;
}

.wf-node-title {
  font-size: 13px;
  color: var(--text-strong);
}

.wf-node-remove {
  width: 22px;
  height: 22px;
  padding: 0;
  border-radius: 6px;
  border: 1px solid var(--border);
  background: transparent;
  color: var(--text-muted);
  font-size: 14px;
  line-height: 1;
  cursor: pointer;
}

.wf-node-remove:hover {
  color: var(--accent-2);
  border-color: var(--accent-2);
}

.wf-node-body {
  padding: 10px 14px 12px;
}

.wf-form {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.wf-field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 11px;
  color: var(--text-muted);
}

.wf-field-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.wf-field-row strong {
  color: var(--text-strong);
  font-weight: 600;
}

.wf-field select,
.wf-field input[type="number"],
.wf-field input[type="text"] {
  width: 100%;
  padding: 5px 8px;
  font-size: 12px;
  border-radius: 7px;
  border: 1px solid var(--border);
  background: var(--input-bg);
  color: var(--input-text);
}

.wf-field input[type="range"] {
  width: 100%;
  margin: 2px 0;
}

.wf-grid-two {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px;
}

.wf-advanced {
  border-top: 1px dashed var(--border);
  padding-top: 6px;
  margin-top: 2px;
}

.wf-advanced summary {
  cursor: pointer;
  color: var(--text-muted);
  font-size: 11px;
  user-select: none;
}

.wf-advanced-body {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-top: 8px;
}

.wf-preview-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 6px;
  padding-top: 6px;
  border-top: 1px dashed var(--border);
}

.wf-preview-item {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}

.wf-preview-label {
  font-size: 11px;
  color: var(--text-muted);
}

.wf-preview-frame {
  width: 100%;
  height: 76px;
  border-radius: 7px;
  border: 1px dashed var(--border);
  background: color-mix(in srgb, var(--bg) 75%, transparent);
  overflow: hidden;
  display: flex;
  align-items: center;
  justify-content: center;
  text-decoration: none;
}

.wf-preview-frame.is-ready {
  border-style: solid;
  cursor: pointer;
}

.wf-preview-frame img {
  width: 100%;
  height: 100%;
  object-fit: contain;
  display: block;
}

.wf-preview-empty {
  font-size: 11px;
  color: var(--text-muted);
}

.wf-media-box {
  width: 100%;
  height: 124px;
  border-radius: 8px;
  border: 1px dashed var(--border);
  background: color-mix(in srgb, var(--bg) 75%, transparent);
  overflow: hidden;
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  margin-bottom: 8px;
}

.wf-media-thumb {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}

.wf-media-placeholder {
  color: var(--text-muted);
  font-size: 12px;
  text-align: center;
  padding: 8px;
}

.wf-node-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.wf-filename {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-muted);
  font-size: 11px;
}

.wf-mini-btn {
  padding: 4px 8px;
  font-size: 11px;
  flex-shrink: 0;
}

.wf-kv-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.wf-kv {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.wf-kv span {
  color: var(--text-muted);
  flex-shrink: 0;
}

.wf-kv strong {
  color: var(--text-strong);
  font-weight: 600;
  text-align: right;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.wf-node.is-skipped {
  opacity: 0.62;
  filter: grayscale(1);
}

.wf-runtime {
  display: grid;
  gap: 5px;
  padding: 9px 15px;
  border-top: 1px solid var(--border);
  overflow-wrap: anywhere;
  font-variant-numeric: tabular-nums;
}

.wf-runtime:empty {
  display: none;
}

.wf-runtime progress {
  width: 100%;
  height: 8px;
  accent-color: var(--accent);
}

.wf-runtime a {
  padding: 6px;
  border-radius: 6px;
  text-align: center;
  background: var(--surface-strong);
  color: var(--text-strong);
}

:deep(.wf-handle) {
  box-sizing: border-box;
  z-index: 1;
  width: 12px;
  height: 12px;
  border-radius: 50%;
  background: var(--accent);
  border: 2px solid var(--bg);
}

/* 伪元素从内边缘计算，补上两侧边框。向卡片内最多延伸 14 像素。 */
:deep(.wf-handle)::before {
  content: "";
  position: absolute;
  inset: calc(4px - var(--wf-handle-hit) / 2);
  background: transparent;
  border-radius: 50%;
}

:deep(.wf-handle.vue-flow__handle-right)::before {
  left: max(-10px, calc(4px - var(--wf-handle-hit) / 2));
}

:deep(.wf-handle.vue-flow__handle-left)::before {
  right: max(-10px, calc(4px - var(--wf-handle-hit) / 2));
}

:deep(.wf-handle--in) {
  background: #6cc5ff;
}

:deep(.wf-handle--true) {
  top: 36%;
  background: #38a875;
}

:deep(.wf-handle--false) {
  top: 70%;
  background: #7d8da3;
}

:deep(.wf-handle--error) {
  top: auto;
  bottom: 14px;
  transform: translate(50%, 50%);
  background: #e56060;
}

.wf-port-label {
  position: absolute;
  left: calc(100% + 5px);
  top: 50%;
  transform: translateY(-50%);
  padding: 1px 3px;
  border-radius: 4px;
  background: var(--surface);
  color: var(--text);
  font-size: 10px;
  white-space: nowrap;
  pointer-events: none;
}
</style>
