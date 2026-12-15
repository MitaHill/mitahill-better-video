<template>
  <div
    class="wf-node"
    :class="[`wf-node--${kind}`, { 'is-selected': selected }]"
  >
    <Handle
      v-if="hasInput"
      type="target"
      :position="Position.Left"
      class="wf-handle wf-handle--in nodrag nopan nowheel"
    />

    <div class="wf-node-header">
      <div class="wf-node-title-group">
        <span class="wf-node-badge">{{ badgeText }}</span>
        <strong class="wf-node-title">{{ titleText }}</strong>
      </div>
      <button
        v-if="removable"
        type="button"
        class="wf-node-remove nodrag nopan nowheel"
        title="删除节点"
        @click.stop="onRemove(id)"
      >
        ×
      </button>
    </div>

    <div class="wf-node-body">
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
            <span>点击选择视频 / 图片 / 音频</span>
          </div>
        </div>
        <div class="wf-node-meta">
          <span class="wf-filename" :title="inputFile?.name || ''">
            {{ inputFile ? inputFile.name : "未选择输入文件" }}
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
              <option v-for="item in enhanceModelOptions" :key="item.value" :value="item.value">
                {{ item.label }}
              </option>
            </select>
          </label>

          <label class="wf-field">
            <span class="wf-field-row">
              <span>放大倍率</span>
              <strong>{{ enhanceForm.upscale }}x</strong>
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
              <option v-for="item in enhanceCodecOptions" :key="item.value" :value="item.value">
                {{ item.label }}
              </option>
            </select>
          </label>

          <label class="wf-field">
            <span class="wf-field-row">
              <span>CRF 质量</span>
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
        </div>
      </template>

      <template v-else-if="kind === 'transcribe' && transcribeForm">
        <div class="wf-form nodrag nopan nowheel">
          <label class="wf-field">
            <span>转录引擎</span>
            <select v-model="transcribeForm.transcriptionBackend" :disabled="transcribePolicy.isDisabled('transcriptionBackend')">
              <option value="whisper">{{ TRANSCRIPTION_LITE ? "Whisper（NPU）" : "Faster-Whisper" }}</option>
              <option value="elevenlabs">ElevenLabs Scribe v2</option>
            </select>
          </label>

          <label v-if="transcribeForm.transcriptionBackend === 'whisper'" class="wf-field">
            <span>识别模型</span>
            <select
              v-model="transcribeForm.whisperModel"
              :disabled="transcribePolicy.isDisabled('whisperModel') || installedWhisperModels.length === 0"
            >
              <option v-if="installedWhisperModels.length === 0" value="">请先在管理中心下载模型</option>
              <option v-for="modelId in installedWhisperModels" :key="modelId" :value="modelId">
                {{ modelId }}
              </option>
            </select>
          </label>

          <label class="wf-field">
            <span>输出类型</span>
            <select v-model="transcribeForm.transcribeMode" :disabled="transcribePolicy.isDisabled('transcribeMode')">
              <option value="subtitle_zip">字幕与文本 ZIP</option>
              <option value="subtitled_video">带软字幕视频</option>
              <option value="subtitle_and_video_zip">字幕 + 视频 ZIP</option>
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
                    <option value="srt">SRT</option>
                    <option value="vtt">WebVTT</option>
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
              <option value="mp4">MP4</option>
              <option value="mkv">MKV</option>
              <option value="mov">MOV</option>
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

    <Handle
      v-if="hasOutput"
      type="source"
      :position="Position.Right"
      class="wf-handle wf-handle--out nodrag nopan nowheel"
    />
    <Handle
      v-for="port in branchPorts"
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
import { computed, ref } from "vue";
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
import { useFieldPolicy } from "../../../composables/workbench/useFieldPolicy";

const props = defineProps({
  id: { type: String, required: true },
  data: { type: Object, required: true },
  selected: { type: Boolean, default: false },
  getFieldPolicy: { type: Function, required: true },
  transcriptionRuntimeConfig: { type: Object, default: null },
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
const PORT_LABELS = { true: "True", false: "False", error: "失败兜底" };
const numericCondition = computed(() => NUMERIC_CONDITION_FIELDS.has(props.data.state?.field));

const normalizeRetries = () => {
  props.data.state.maxRetries = normalizeMaxRetries(props.data.state.maxRetries);
};

const changeConditionField = (field) => {
  props.data.state.field = field;
  props.data.state.operator = NUMERIC_CONDITION_FIELDS.has(field) ? "lt" : "eq";
  props.data.state.value = field === "has_audio" ? true : "";
};
const removable = computed(() => kind.value !== "input" && kind.value !== "output");

const enhanceForm = computed(() => props.data?.state?.enhanceForm || null);
const transcribeForm = computed(() => props.data?.state?.transcribeForm || null);
const convertForm = computed(() => props.data?.state?.convertForm || null);

const enhancePolicy = useFieldPolicy(props.getFieldPolicy, "enhance");
const transcribePolicy = useFieldPolicy(props.getFieldPolicy, "transcribe");

const ENHANCE_MODELS = Object.freeze(
  TRANSCRIPTION_LITE
    ? {
        "realesr-general-x4v3": "通用高清 FP16（推荐）",
        "realesr-general-x4v3-int8": "通用快速 INT8",
      }
    : {
        "realesrgan-x4plus": "通用高清 / realesrgan-x4plus",
        "realesrgan-x4plus-anime": "二次元 / realesrgan-x4plus-anime",
        "realesr-animevideov3": "二次元视频快速 / realesr-animevideov3",
        "realesr-general-x4v3": "通用快速 / realesr-general-x4v3",
        "real-hat-gan-x4": "高质量真实图像 / real-hat-gan-x4",
      }
);

const enhanceModelOptions = computed(() =>
  enhancePolicy.allowed("modelName", Object.keys(ENHANCE_MODELS)).map((value) => ({
    value,
    label: ENHANCE_MODELS[value] || value,
  }))
);

const enhanceCodecOptions = computed(() =>
  enhancePolicy.allowed("outputCodec", enhanceForm.value?.outputCodecOptions || []).map((value) => ({
    value,
    label: value === "h265" ? "H.265 / HEVC" : value === "av1" ? "AV1" : String(value || "").toUpperCase(),
  }))
);

const installedWhisperModels = computed(() => {
  const list = props.transcriptionRuntimeConfig?.transcription?.installed_models;
  return Array.isArray(list) ? list : [];
});

const translationEnabled = computed(() => Boolean(props.transcriptionRuntimeConfig?.translation?.enabled));
const sourceLanguageOptions = TRANSCRIPTION_LANGUAGE_OPTIONS;
const targetLanguageOptions = TRANSCRIPTION_TARGET_LANGUAGE_OPTIONS;

const badgeText = computed(() => {
  if (kind.value === "input") return "SOURCE";
  if (kind.value === "enhance") return TRANSCRIPTION_LITE ? "SUPER-RES · NPU" : "SUPER-RES · GPU";
  if (kind.value === "transcribe") return "ASR / LLM";
  if (kind.value === "convert") return "CONVERT";
  if (kind.value === "condition") return "CONDITION";
  if (kind.value === "gate") return "GATE";
  return "OUTPUT";
});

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
  padding: 10px 12px 12px;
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

:deep(.wf-handle) {
  width: 12px;
  height: 12px;
  border-radius: 50%;
  background: var(--accent);
  border: 2px solid var(--bg);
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
