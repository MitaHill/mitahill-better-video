<template>
  <WorkflowCanvasStudio
    v-if="activeCategory === 'chain'"
    class="workbench-canvas"
    :style="tabStart"
    :theme-mode="themeMode"
    :workflow="chain"
    :get-field-policy="getFieldPolicy"
    :transcription-runtime-config="transcriptionRuntimeConfig"
    :loading-submit="loading.submit"
    :submit-error="submitError"
    :submit-warnings="submitWarnings"
    :submit-task="submitTask"
    :status="status"
    @update:theme-mode="onThemeModeChange"
    @switch-category="switchCategory"
  >
    <TaskStatusPanel
      :status-query="statusQuery"
      :status="status"
      :status-class="statusClass"
      :progress-details="progressDetails"
      :resolution="resolution"
      :task-ids="taskIds"
      :preview="preview"
      :live="live"
      :is-preview-supported="isPreviewSupported"
      :param-rows="paramRows"
      :status-error="statusError"
      :fetch-status="fetchStatus"
      :resume-task="resumeTask"
      :resume-pending="resumePending"
      :download-result="downloadResult"
      @update:status-query="setStatusQuery"
    />
  </WorkflowCanvasStudio>

  <div v-else class="app-shell">
    <WorkbenchHeader
      :style="tabStart"
      :theme-mode="themeMode"
      :active-category="activeCategory"
      @update:theme-mode="onThemeModeChange"
      @switch-category="switchCategory"
    />

    <section class="panel-grid">
      <template v-if="activeCategory !== 'admin'">
        <TaskCreatePanel
          :active-category="activeCategory"
          :enhance-form="enhanceForm"
          :convert-form="convertForm"
          :convert-media-info="convertMediaInfo"
          :transcribe-form="transcribeForm"
          :transcribe-media-info="transcribeMediaInfo"
              :loading-submit="loading.submit"
          :submit-error="submitError"
          :submit-warnings="submitWarnings"
          :on-enhance-file-change="onEnhanceFileChange"
          :on-convert-media-change="onConvertMediaChange"
          :on-transcribe-media-change="onTranscribeMediaChange"
          :on-transcribe-low-data-toggle="onTranscribeLowDataToggle"
          :on-watermark-images-change="onWatermarkImagesChange"
              :add-watermark-segment="addWatermarkSegment"
          :remove-watermark-segment="removeWatermarkSegment"
          :get-field-policy="getFieldPolicy"
          :transcription-runtime-config="transcriptionRuntimeConfig"
          :chain="chain"
          :submit-task="submitTask"
        />

        <TaskStatusPanel
          :status-query="statusQuery"
          :status="status"
          :status-class="statusClass"
          :progress-details="progressDetails"
          :resolution="resolution"
          :task-ids="taskIds"
          :preview="preview"
          :live="live"
          :is-preview-supported="isPreviewSupported"
          :param-rows="paramRows"
          :status-error="statusError"
          :fetch-status="fetchStatus"
          :resume-task="resumeTask"
          :resume-pending="resumePending"
          :download-result="downloadResult"
          @update:status-query="setStatusQuery"
        />
      </template>

      <template v-else>
        <AdminPanel :active="activeCategory === 'admin'" />
      </template>
    </section>

    <div class="app-signature">{{ buildInfo.channel }} <code>{{ buildInfo.gitHash }}</code></div>
  </div>
</template>

<script setup>
import { ref, watch } from "vue";
import { computeActiveIndex, computeSliderStyle } from "../components/navigation/topTabsLayout";
import { CATEGORY_TABS } from "../constants/workbench";
import TaskCreatePanel from "../components/workbench/TaskCreatePanel.vue";
import TaskStatusPanel from "../components/workbench/TaskStatusPanel.vue";
import WorkbenchHeader from "../components/workbench/WorkbenchHeader.vue";
import WorkflowCanvasStudio from "../components/workbench/workflow/WorkflowCanvasStudio.vue";
import AdminPanel from "../components/admin/AdminPanel.vue";
import { useWorkbenchController } from "../composables/useWorkbenchController";

const buildInfo = __BUILD_INFO__;

const {
  activeCategory,
  themeMode,
  enhanceForm,
  convertForm,
  convertMediaInfo,
  transcribeForm,
  transcribeMediaInfo,
  taskIds,
  submitError,
  submitWarnings,
  statusQuery,
  status,
  statusError,
  loading,
  preview,
  live,
  isPreviewSupported,
  resolution,
  paramRows,
  statusClass,
  progressDetails,
  onEnhanceFileChange,
  onConvertMediaChange,
  onTranscribeMediaChange,
  onTranscribeLowDataToggle,
  onWatermarkImagesChange,
  addWatermarkSegment,
  removeWatermarkSegment,
  transcriptionRuntimeConfig,
  chain,
  getFieldPolicy,
  submitTask,
  fetchStatus,
  resumeTask,
  resumePending,
  downloadResult,
  onThemeModeChange,
  switchCategory,
  setStatusQuery,
} = useWorkbenchController();

// 切换布局会重新挂载页签，让新滑块从上一个页签的位置开始过渡。
const tabStart = ref(null);
watch(activeCategory, (current, previous) => {
  if (current !== "chain" && previous !== "chain") return;
  const index = computeActiveIndex(CATEGORY_TABS, previous);
  tabStart.value = { "--tab-start": computeSliderStyle(index, CATEGORY_TABS.length).left };
});
</script>
