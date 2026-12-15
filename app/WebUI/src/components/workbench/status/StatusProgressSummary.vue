<template>
  <div class="status-progress-shell">
    <div class="status-progress-head">
      <div>
        <p class="notice">{{ status.message }}</p>
        <p v-if="progressDetails" class="notice">{{ progressDetails }}</p>
      </div>
    </div>

    <div class="progress" style="margin: 12px 0;"><span :style="{ width: `${progressValue}%` }"></span></div>
    <div v-if="subProgressPercent !== null" class="progress status-progress-sub">
      <span :style="{ width: `${subProgressPercent}%` }"></span>
    </div>

    <div class="status-live-grid">
      <div class="status-live-card">
        <div class="status-live-label">当前阶段</div>
        <strong>{{ stageLabel || "-" }}</strong>
      </div>
      <div class="status-live-card">
        <div class="status-live-label">当前项</div>
        <strong>{{ itemText }}</strong>
      </div>
      <div class="status-live-card">
        <div class="status-live-label">子进度</div>
        <strong>{{ unitText }}</strong>
      </div>
      <div class="status-live-card">
        <div class="status-live-label">{{ acceleratorLabel }}</div>
        <strong>{{ gpuText }}</strong>
      </div>
    </div>

    <div v-if="!status.is_batch" class="panel" style="margin-top: 16px; background: rgba(255,255,255,0.05);">
      <p class="notice">文件：{{ status.video_info?.filename || "未知" }}</p>
      <p class="notice">分辨率：{{ resolution }}</p>
      <p class="notice">大小：{{ sizeText }}</p>
      <p class="notice" v-if="status.video_info?.video_count">批量视频：{{ status.video_info.video_count }}</p>
      <p class="notice" v-if="status.video_info?.audio_count !== undefined">批量音频：{{ status.video_info.audio_count }}</p>
    </div>
  </div>
</template>

<script setup>
import { computed } from "vue";
import { TRANSCRIPTION_LITE } from "../../../constants/edition";
import { resolveStageLabel } from "../../../composables/workbench/statusViewBuilders";

const props = defineProps({
  status: {
    type: Object,
    required: true,
  },
  live: {
    type: Object,
    required: true,
  },
  progressDetails: {
    type: String,
    required: true,
  },
  resolution: {
    type: String,
    required: true,
  },
});

const clampPercent = (value) => {
  const numeric = Number(value);
  if (!Number.isFinite(numeric)) return 0;
  return Math.max(0, Math.min(100, Math.round(numeric)));
};

const progressValue = computed(() => clampPercent(props.status.progress || 0));
const category = computed(() => String(props.status?.task_params?.task_category || "").trim().toLowerCase());
const stageLabel = computed(() => {
  const status = props.status.status;
  const stage = ["PAUSED", "SKIPPED"].includes(status) ? status : props.live.stage;
  return resolveStageLabel(stage, category.value);
});

const itemText = computed(() => {
  const label = String(props.live.itemLabel || "").trim();
  const index = Number(props.live.itemIndex || 0);
  const count = Number(props.live.itemCount || 0);
  if (!count) return "-";
  return `${label || "当前项"} ${index}/${count}`;
});

const unitText = computed(() => {
  const label = String(props.live.unitLabel || "").trim();
  const done = Number(props.live.unitDone || 0);
  const total = Number(props.live.unitTotal || 0);
  if (!total) return "-";
  return `${label || "进度"} ${done}/${total}`;
});

const acceleratorLabel = computed(() => (TRANSCRIPTION_LITE ? "神经处理器" : "图形处理器"));

const gpuText = computed(() => {
  if (props.live.gpu === null || props.live.gpu === undefined || props.live.gpu === "") {
    return "-";
  }
  const value = Number(props.live.gpu);
  return Number.isFinite(value) ? `${Math.round(value)}%` : "-";
});

const subProgressPercent = computed(() => {
  const total = Number(props.live.unitTotal || 0);
  if (!total) return null;
  const done = Number(props.live.unitDone || 0);
  return clampPercent((done / total) * 100);
});

const sizeText = computed(() => {
  const value = Number(props.status?.video_info?.size_mb || 0);
  return value > 0 ? `${value} 兆字节` : "-";
});
</script>
