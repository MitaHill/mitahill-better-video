<template>
  <div class="param-section">
    <div class="param-title">画面参数</div>
    <div class="field">
      <label>模型</label>
      <select v-model="enhanceForm.modelName" :disabled="isDisabled('modelName')">
        <option v-for="item in modelOptions" :key="item.value" :value="item.value">{{ item.label }}</option>
      </select>
    </div>
    <div class="field">
      <label>放大倍率：{{ enhanceForm.upscale }}x</label>
      <input
        v-model.number="enhanceForm.upscale"
        type="range"
        :min="numMin('upscale', 2)"
        :max="numMax('upscale', 4)"
        :step="numStep('upscale', 1)"
        :disabled="isDisabled('upscale')"
      />
    </div>
    <div class="field" v-if="!TRANSCRIPTION_LITE">
      <label>切片大小：{{ enhanceForm.tile }}</label>
      <input
        v-model.number="enhanceForm.tile"
        type="range"
        :min="numMin('tile', 64)"
        :max="numMax('tile', 512)"
        :step="numStep('tile', 64)"
        :disabled="isDisabled('tile')"
      />
    </div>
    <div class="field" v-if="!TRANSCRIPTION_LITE && enhanceForm.modelName.includes('general')">
      <label>降噪强度：{{ enhanceForm.denoise.toFixed(2) }}</label>
      <input
        v-model.number="enhanceForm.denoise"
        type="range"
        :min="numMin('denoise', 0)"
        :max="numMax('denoise', 1)"
        :step="numStep('denoise', 0.05)"
        :disabled="isDisabled('denoise')"
      />
    </div>
  </div>
</template>

<script setup>
import { computed } from "vue";
import { TRANSCRIPTION_LITE } from "../../../constants/edition";
import { useFieldPolicy } from "../../../composables/workbench/useFieldPolicy";

const props = defineProps({
  enhanceForm: {
    type: Object,
    required: true,
  },
  getFieldPolicy: {
    type: Function,
    required: true,
  },
});

const MODEL_LABELS = Object.freeze(
  TRANSCRIPTION_LITE
    ? {
        "realesr-general-x4v3": "RKNN NPU 通用高清 FP16（推荐） / realesr-general-x4v3",
        "realesr-general-x4v3-int8": "RKNN NPU 通用快速 INT8 / realesr-general-x4v3-int8",
      }
    : {
        "realesrgan-x4plus": "通用高清 / realesrgan-x4plus",
        "realesrgan-x4plus-anime": "二次元 / realesrgan-x4plus-anime",
        "realesr-animevideov3": "二次元视频快速 / realesr-animevideov3",
        "realesr-general-x4v3": "通用快速 / realesr-general-x4v3",
        "real-hat-gan-x4": "高质量真实图像 / real-hat-gan-x4",
      }
);

const { isDisabled, allowed, numMin, numMax, numStep } = useFieldPolicy(props.getFieldPolicy, "enhance");

const modelOptions = computed(() =>
  allowed("modelName", Object.keys(MODEL_LABELS)).map((value) => ({
    value,
    label: MODEL_LABELS[value] || value,
  }))
);
</script>

<style scoped>
.auto-tile-note {
  color: var(--text-muted);
  font-size: 0.86rem;
  margin-bottom: 12px;
}
</style>
