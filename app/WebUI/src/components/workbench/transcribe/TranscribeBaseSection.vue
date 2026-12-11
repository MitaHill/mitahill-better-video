<template>
  <div class="param-section">
    <div class="param-title">转录基础</div>

    <div class="field" v-if="showSourcePicker">
      <label>上传音频或视频（可多选）</label>
      <input ref="mediaInput" class="file-input-hidden" type="file" multiple accept="video/*,audio/*" @change="onTranscribeMediaChange" />
      <div class="file-picker-row">
        <button type="button" class="secondary" @click="openMediaPicker">
          {{ selectedFileCount ? "重新选择文件" : "选择文件" }}
        </button>
        <span v-if="selectedFileCount" class="selected-file-count">已选择 {{ selectedFileCount }} 个文件</span>
      </div>
    </div>

    <div class="media-list" v-if="showSourcePicker && transcribeMediaInfo.length">
      <div class="media-row" v-for="item in transcribeMediaInfo" :key="item.filename + ':' + item.size_mb">
        <span>{{ item.filename }}</span>
        <span>{{ item.has_video ? "视频" : item.has_audio ? "音频" : "未知" }}</span>
        <span v-if="item.duration">{{ Math.round(item.duration) }}s</span>
        <span v-if="item.audio_sample_rate">{{ item.audio_sample_rate }} Hz</span>
      </div>
    </div>

    <div class="inline-grid two">
      <div v-if="!TRANSCRIPTION_LITE" class="field compact">
        <label>转录类型</label>
        <select v-model="transcribeForm.transcribeMode" :disabled="isDisabled('transcribeMode') || transcribeForm.lowDataTransfer">
          <option v-for="item in transcribeModeOptions" :key="item.value" :value="item.value">{{ item.label }}</option>
        </select>
      </div>
      <div class="field compact">
        <label>字幕格式</label>
        <select v-model="transcribeForm.subtitleFormat" :disabled="isDisabled('subtitleFormat')">
          <option v-for="item in subtitleFormatOptions" :key="item.value" :value="item.value">{{ item.label }}</option>
        </select>
      </div>
    </div>

    <div v-if="TRANSCRIPTION_LITE" class="field compact">
      <span>ElevenLabs Scribe v2</span>
      <p class="notice">音频会发送至 ElevenLabs，并可能产生费用。</p>
      <p v-if="!elevenLabsConfigured" class="notice">请在部署目录的 .env 中配置 ElevenLabs API Key。</p>
    </div>
    <div v-else class="inline-grid two">
      <div class="field compact">
        <label>转录引擎</label>
        <select v-model="transcribeForm.transcriptionBackend">
          <option value="whisper">Faster-Whisper（本地）</option>
          <option value="elevenlabs" :disabled="!elevenLabsConfigured">ElevenLabs Scribe v2（云端）</option>
        </select>
        <p v-if="!elevenLabsConfigured" class="notice">可在管理中心配置 ElevenLabs API Key。</p>
      </div>
      <div v-if="transcribeForm.transcriptionBackend === 'whisper'" class="field compact">
        <label>Whisper 模型</label>
        <select v-model="transcribeForm.whisperModel" :disabled="isDisabled('whisperModel') || !whisperModelOptions.length">
          <option v-for="model in whisperModelOptions" :key="model" :value="model">{{ model }}</option>
        </select>
        <p v-if="!whisperModelOptions.length" class="notice">未检测到已安装模型，请先在管理中心下载模型。</p>
      </div>
      <div v-else class="field compact">
        <label>模型</label>
        <input value="scribe_v2" disabled />
        <p class="notice">音频会发送至 ElevenLabs，并可能产生费用。</p>
      </div>
    </div>

    <div class="inline-grid two">
      <div class="field compact">
        <label>语言</label>
        <select v-model="transcribeForm.language" :disabled="isDisabled('language')">
          <option v-for="item in languageOptions" :key="item.value" :value="item.value">{{ item.label }}</option>
        </select>
      </div>
    </div>

    <div class="field compact">
      <label>翻译到</label>
      <p v-if="TRANSCRIPTION_LITE && !runtimeConfig?.translation?.enabled" class="notice">选用翻译前，请在部署目录的 .env 中配置 DeepSeek。</p>
      <select v-model="transcribeForm.translateTo" :disabled="isDisabled('translateTo')">
        <option value="">不翻译</option>
        <option v-for="item in translateTargetOptions" :key="item.value" :value="item.value">{{ item.label }}</option>
      </select>
    </div>

    <div v-if="showSourcePicker && !TRANSCRIPTION_LITE" class="field low-data-field">
      <label class="check-inline">
        <input
          type="checkbox"
          v-model="transcribeForm.lowDataTransfer"
          @change="onLowDataTransferChange"
        />
        <span>低数据传输</span>
      </label>
      <p class="notice">开启后在浏览器中先提取音频，只提交音频到后端。仅适用于字幕与文本。</p>
      <p v-if="transcribeForm.lowDataMessage" class="notice">{{ transcribeForm.lowDataMessage }}</p>
    </div>
  </div>
</template>

<script setup>
import { TRANSCRIPTION_LITE } from "../../../constants/edition";
import { computed, ref } from "vue";
import {
  TRANSCRIPTION_LANGUAGE_CODES,
  TRANSCRIPTION_LANGUAGE_OPTIONS,
  TRANSCRIPTION_TARGET_LANGUAGE_CODES,
  TRANSCRIPTION_TARGET_LANGUAGE_OPTIONS,
} from "../../../constants/transcriptionLanguages";
import { useFieldPolicy } from "../../../composables/workbench/useFieldPolicy";

const props = defineProps({
  transcribeForm: {
    type: Object,
    required: true,
  },
  transcribeMediaInfo: {
    type: Array,
    default: () => [],
  },
  onTranscribeMediaChange: {
    type: Function,
    default: () => {},
  },
  onTranscribeLowDataToggle: {
    type: Function,
    default: () => {},
  },
  // 链式任务的输入来自上一步，这里不需要再选文件
  showSourcePicker: {
    type: Boolean,
    default: true,
  },
  getFieldPolicy: {
    type: Function,
    required: true,
  },
  runtimeConfig: {
    type: Object,
    default: null,
  },
});

const { isDisabled, allowed } = useFieldPolicy(props.getFieldPolicy, "transcribe");
const mediaInput = ref(null);

const openMediaPicker = () => {
  mediaInput.value?.click();
};

const onLowDataTransferChange = () => {
  props.onTranscribeLowDataToggle();
};

const selectedFileCount = computed(() => {
  const files = props.transcribeForm?.mediaFiles;
  return Array.isArray(files) ? files.length : 0;
});

const elevenLabsConfigured = computed(() => Boolean(props.runtimeConfig?.transcription?.elevenlabs_configured));

const transcribeModeOptions = computed(() =>
  allowed("transcribeMode", ["subtitle_zip", "subtitled_video", "subtitle_and_video_zip"]).map((value) => ({
    value,
    label:
      value === "subtitle_zip"
        ? "字幕与文本"
        : value === "subtitled_video"
          ? "生成带字幕视频（单视频直出 / 批量 ZIP）"
          : value === "subtitle_and_video_zip"
            ? "字幕与视频（统一 ZIP）"
            : value,
  }))
);

const subtitleFormatOptions = computed(() =>
  allowed("subtitleFormat", ["srt", "vtt"]).map((value) => ({
    value,
    label: String(value || "").toUpperCase(),
  }))
);

const whisperModelOptions = computed(() => {
  const installed = props.runtimeConfig?.transcription?.installed_models;
  const models = Array.isArray(installed) ? installed : [];
  const allowedModels = new Set(allowed("whisperModel", models).map((item) => String(item || "").trim().toLowerCase()));
  return models
    .map((item) => String(item || "").trim().toLowerCase())
    .filter((item) => item.length > 0 && allowedModels.has(item));
});

const languageOptions = computed(() => {
  const constrained = allowed("language", TRANSCRIPTION_LANGUAGE_CODES);
  const constrainedSet = new Set(
    constrained.map((item) => String(item || "").trim().toLowerCase()).filter((item) => item.length > 0)
  );

  const base = TRANSCRIPTION_LANGUAGE_OPTIONS.filter((item) =>
    constrainedSet.has(String(item.value || "").trim().toLowerCase())
  );

  const seen = new Set(base.map((item) => String(item.value || "").trim().toLowerCase()));
  const extras = constrained
    .map((value) => String(value || "").trim())
    .filter((value) => value.length > 0 && !seen.has(value.toLowerCase()))
    .map((value) => ({ value, label: `${value} (${value})` }));
  return [...base, ...extras];
});

const translateTargetOptions = computed(() => {
  const constrained = allowed("translateTo", TRANSCRIPTION_TARGET_LANGUAGE_CODES);
  const constrainedSet = new Set(
    constrained.map((item) => String(item || "").trim().toLowerCase()).filter((item) => item.length > 0)
  );

  const base = TRANSCRIPTION_TARGET_LANGUAGE_OPTIONS.filter((item) =>
    constrainedSet.has(String(item.value || "").trim().toLowerCase())
  );

  const seen = new Set(base.map((item) => String(item.value || "").trim().toLowerCase()));
  const extras = constrained
    .map((value) => String(value || "").trim())
    .filter((value) => value.length > 0 && !seen.has(value.toLowerCase()))
    .map((value) => ({ value, label: `${value} (${value})` }));

  return [...base, ...extras];
});
</script>
