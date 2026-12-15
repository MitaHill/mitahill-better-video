<template>
  <div
    class="wf-node"
    :class="[`wf-node--${kind}`, { 'is-selected': selected }]"
  >
    <Handle
      v-if="hasInput"
      type="target"
      :position="Position.Left"
      class="wf-handle wf-handle--in"
    />

    <div class="wf-node-header">
      <div class="wf-node-title-group">
        <span class="wf-node-badge">{{ badgeText }}</span>
        <strong class="wf-node-title">{{ titleText }}</strong>
      </div>
      <button
        v-if="removable"
        type="button"
        class="wf-node-remove"
        title="删除节点"
        @click.stop="onRemove(id)"
      >
        ×
      </button>
    </div>

    <div class="wf-node-body">
      <template v-if="kind === 'input'">
        <div class="wf-media-box" @click.stop="openPicker">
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
          <button type="button" class="secondary wf-mini-btn" @click.stop="openPicker">
            {{ inputFile ? "更换" : "选择" }}
          </button>
        </div>
        <input ref="fileInput" class="file-input-hidden" type="file" @change="onFileChange" />
      </template>

      <template v-else-if="kind === 'enhance'">
        <div class="wf-kv-list">
          <div class="wf-kv">
            <span>加速</span>
            <strong>{{ TRANSCRIPTION_LITE ? "RK3588 NPU" : "NVIDIA GPU" }}</strong>
          </div>
          <div class="wf-kv">
            <span>模型</span>
            <strong>{{ data.state?.enhanceForm?.modelName || "-" }}</strong>
          </div>
          <div class="wf-kv">
            <span>倍率 / 编码</span>
            <strong>{{ data.state?.enhanceForm?.upscale || 4 }}x · {{ String(data.state?.enhanceForm?.outputCodec || "h264").toUpperCase() }}</strong>
          </div>
        </div>
      </template>

      <template v-else-if="kind === 'transcribe'">
        <div class="wf-kv-list">
          <div class="wf-kv">
            <span>引擎</span>
            <strong>{{ data.state?.transcribeForm?.transcriptionBackend === "elevenlabs" ? "ElevenLabs" : (TRANSCRIPTION_LITE ? "Whisper NPU" : "Whisper GPU") }}</strong>
          </div>
          <div class="wf-kv">
            <span>模型</span>
            <strong>{{ data.state?.transcribeForm?.transcriptionBackend === "elevenlabs" ? "scribe_v2" : (data.state?.transcribeForm?.whisperModel || "-") }}</strong>
          </div>
          <div class="wf-kv">
            <span>输出 / 翻译</span>
            <strong>{{ modeLabel }} · {{ data.state?.transcribeForm?.translateTo ? `译→${data.state.transcribeForm.translateTo}` : "仅原文" }}</strong>
          </div>
        </div>
      </template>

      <template v-else-if="kind === 'convert'">
        <div class="wf-kv-list">
          <div class="wf-kv">
            <span>模式</span>
            <strong>{{ data.state?.convertForm?.convertMode || "transcode" }}</strong>
          </div>
          <div class="wf-kv">
            <span>容器</span>
            <strong>{{ String(data.state?.convertForm?.outputFormat || "mp4").toUpperCase() }}</strong>
          </div>
        </div>
      </template>

      <template v-else-if="kind === 'output'">
        <div class="wf-kv-list">
          <div class="wf-kv">
            <span>产物形态</span>
            <strong>{{ outputSummary }}</strong>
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
      class="wf-handle wf-handle--out"
    />
  </div>
</template>

<script setup>
import { computed, ref } from "vue";
import { Handle, Position } from "@vue-flow/core";
import { TRANSCRIPTION_LITE } from "../../../constants/edition";

const props = defineProps({
  id: { type: String, required: true },
  data: { type: Object, required: true },
  selected: { type: Boolean, default: false },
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
const hasOutput = computed(() => kind.value !== "output");
const removable = computed(() => kind.value !== "input" && kind.value !== "output");

const badgeText = computed(() => {
  if (kind.value === "input") return "SOURCE";
  if (kind.value === "enhance") return "SUPER-RES";
  if (kind.value === "transcribe") return "ASR / LLM";
  if (kind.value === "convert") return "CONVERT";
  return "OUTPUT";
});

const titleText = computed(() => {
  if (kind.value === "input") return "输入媒体";
  if (kind.value === "enhance") return "超分增强";
  if (kind.value === "transcribe") return "转录与翻译";
  if (kind.value === "convert") return "格式转换";
  return "输出产物";
});

const modeLabel = computed(() => {
  const mode = props.data?.state?.transcribeForm?.transcribeMode;
  if (mode === "subtitled_video") return "软字幕视频";
  if (mode === "subtitle_and_video_zip") return "字幕+视频ZIP";
  return "字幕ZIP";
});

const openPicker = () => {
  fileInput.value?.click();
};
</script>

<style scoped>
.wf-node {
  width: 248px;
  border-radius: 12px;
  background: var(--surface);
  border: 1.5px solid var(--border);
  box-shadow: 0 10px 26px rgba(0, 0, 0, 0.28);
  color: var(--text);
  font-size: 12px;
  transition: border-color 0.18s ease, box-shadow 0.18s ease;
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
  padding: 9px 12px;
  border-bottom: 1px solid var(--border);
  background: color-mix(in srgb, var(--surface-strong) 80%, transparent);
  border-radius: 10px 10px 0 0;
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

.wf-media-box {
  width: 100%;
  height: 112px;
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
}

.wf-kv strong {
  color: var(--text-strong);
  font-weight: 600;
  text-align: right;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 148px;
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
</style>
