<template>
  <div class="global-hud-island global-hud-brand">
    <!-- <h1 class="global-brand-title">更好的视频</h1> -->
    <select
      aria-label="界面主题"
      :value="themeMode"
      @change="onThemeModeChange($event.target.value)"
    >
      <option value="auto">自动</option>
      <option value="dark">深色</option>
      <option value="light">浅色</option>
    </select>
    <span class="global-hw-pill">{{ TRANSCRIPTION_LITE ? "RK3588" : "显卡加速" }}</span>
  </div>

  <TopCategoryTabs
    class="global-hud-island global-hud-tabs"
    :active-category="activeCategory"
    :tabs="CATEGORY_TABS"
    @switch="switchCategory"
  />

  <WorkflowCanvasStudio
    v-if="activeCategory === 'chain' && chain.ready.value"
    class="workbench-canvas"
    :workflow="chain"
    :get-field-policy="getFieldPolicy"
    :transcription-runtime-config="transcriptionRuntimeConfig"
    :loading-submit="loading.submit"
    :submit-error="submitError"
    :submit-warnings="submitWarnings"
    :submit-task="submitTask"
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

  <div v-else-if="activeCategory === 'chain'" class="workflow-loading" role="status">
    {{ chain.syncError.value || "正在读取工作流…" }}
    <template v-if="chain.syncError.value">
      <button type="button" @click="chain.retryLoad">重试</button>
      <button type="button" @click="chain.openChain('')">返回草稿</button>
    </template>
  </div>

  <div v-else class="app-shell">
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
import { CATEGORY_TABS } from "../constants/workbench";
import { TRANSCRIPTION_LITE } from "../constants/edition";
import TopCategoryTabs from "../components/navigation/TopCategoryTabs.vue";
import TaskCreatePanel from "../components/workbench/TaskCreatePanel.vue";
import TaskStatusPanel from "../components/workbench/TaskStatusPanel.vue";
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
</script>


<style scoped>
.workflow-loading {
  min-height: 100dvh;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 12px;
}
</style>
