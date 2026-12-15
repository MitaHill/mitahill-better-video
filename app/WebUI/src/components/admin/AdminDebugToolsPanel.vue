<template>
  <div class="panel admin-card">
    <h2>测试</h2>

    <div class="inline-grid two" style="margin-top: 10px;">
      <div class="param-section">
        <div class="param-title">转录模型</div>
        <p class="notice" style="margin-bottom: 10px;">检查模型文件后，使用 {{ TRANSCRIPTION_LITE ? "RKNN NPU" : "GPU" }} 热身识别 5 秒静音音频。</p>
        <div class="field compact" style="margin-bottom: 10px;">
          <label>测试目标模型 ID</label>
          <input
            v-model="selectedModelId"
            list="admin-debug-transcription-models"
            :disabled="loadingModel"
            :placeholder="TRANSCRIPTION_LITE ? '例如 large-v3-turbo-q5_0' : '例如 small / medium / large-v3'"
          />
          <datalist id="admin-debug-transcription-models">
            <option v-for="model in modelTargetOptions" :key="model" :value="model" />
          </datalist>
        </div>
        <button type="button" :disabled="loadingModel || !selectedModelId" @click="triggerModelTest">
          {{ loadingModel ? "测试中..." : "开始测试" }}
        </button>
        <div v-if="modelSteps.length" class="debug-step-list">
          <div
            v-for="step in modelSteps"
            :key="step.key"
            class="debug-step-item"
            :class="`is-${step.status}`"
          >
            <div class="debug-step-head">
              <span>{{ step.label }}</span>
              <strong>{{ toStatusLabel(step.status) }}</strong>
            </div>
            <p class="notice" style="margin: 6px 0 0;">{{ step.message || "-" }}</p>
          </div>
        </div>
        <p v-if="modelError" class="notice" style="color: var(--accent-2); margin-top: 8px;">{{ modelError }}</p>
        <div v-if="modelResultSummary" class="debug-result-card">
          <div class="debug-result-grid">
            <div class="debug-kv">
              <span>结果</span>
              <strong :class="modelResultSummary.ok ? 'ok' : 'bad'">{{ modelResultSummary.ok ? "通过" : "失败" }}</strong>
            </div>
            <div class="debug-kv">
              <span>后端</span>
              <strong>{{ modelResultSummary.backend }}</strong>
            </div>
            <div class="debug-kv">
              <span>模型</span>
              <strong>{{ modelResultSummary.modelId }}</strong>
            </div>
            <div class="debug-kv">
              <span>模式</span>
              <strong>{{ modelResultSummary.mode }}</strong>
            </div>
            <div class="debug-kv" v-if="modelResultSummary.device">
              <span>设备</span>
              <strong>{{ modelResultSummary.device }}</strong>
            </div>
            <div class="debug-kv" v-if="!TRANSCRIPTION_LITE && modelResultSummary.fp16">
              <span>FP16</span>
              <strong>{{ modelResultSummary.fp16 }}</strong>
            </div>
            <div class="debug-kv" v-if="modelResultSummary.elapsedSec !== null">
              <span>耗时</span>
              <strong>{{ modelResultSummary.elapsedSec }}s</strong>
            </div>
            <div class="debug-kv" v-if="modelResultSummary.fileTotal > 0">
              <span>文件检查</span>
              <strong>{{ modelResultSummary.filePassed }}/{{ modelResultSummary.fileTotal }}</strong>
            </div>
          </div>
          <p class="notice" style="margin: 6px 0 0;">{{ modelResultSummary.message }}</p>
        </div>

        <div v-if="modelFileChecks.length" class="hash-table-wrap">
          <table class="hash-table">
            <thead>
              <tr>
                <th>文件</th>
                <th>状态</th>
                <th>说明</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(item, idx) in modelFileChecks" :key="`${item.file}-${idx}`">
                <td :title="item.file">{{ shortFile(item.file) }}</td>
                <td>
                  <span :class="String(item.status || '').toLowerCase() === 'passed' ? 'chip-ok' : 'chip-bad'">
                    {{ String(item.status || '').toLowerCase() === 'passed' ? "通过" : "失败" }}
                  </span>
                </td>
                <td :title="item.message">
                  <span>{{ item.message || "-" }}</span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        <details v-if="modelResult" class="raw-details">
          <summary>查看原始 JSON</summary>
          <pre class="mono" style="margin-top: 8px; white-space: pre-wrap;">{{ stringify(modelResult) }}</pre>
        </details>
      </div>

      <div class="param-section">
        <div class="param-title">翻译源</div>
        <p class="notice" style="margin-bottom: 10px;">使用 OpenAI 兼容 Chat Completions 接口测试当前翻译源。</p>
        <button type="button" :disabled="loadingTranslation" @click="onTestTranslation">
          {{ loadingTranslation ? "测试中..." : "开始测试" }}
        </button>
        <p v-if="translationError" class="notice" style="color: var(--accent-2); margin-top: 8px;">{{ translationError }}</p>

        <div v-if="translationResultSummary" class="debug-result-card">
          <div class="debug-result-grid">
            <div class="debug-kv">
              <span>结果</span>
              <strong :class="translationResultSummary.ok ? 'ok' : 'bad'">
                {{ translationResultSummary.ok ? "通过" : "失败" }}
              </strong>
            </div>
            <div class="debug-kv">
              <span>提供器</span>
              <strong>{{ translationResultSummary.provider }}</strong>
            </div>
            <div class="debug-kv" v-if="translationResultSummary.elapsedSec !== null">
              <span>耗时</span>
              <strong>{{ translationResultSummary.elapsedSec }}s</strong>
            </div>
            <div class="debug-kv" v-if="translationResultSummary.speedGrade">
              <span>速度评估</span>
              <strong>{{ translationResultSummary.speedGrade }}</strong>
            </div>
          </div>
          <p class="notice" style="margin: 6px 0 0;">{{ translationResultSummary.message }}</p>
          <p v-if="translationResultSummary.replyPreview" class="notice" style="margin: 4px 0 0;">
            回复预览：{{ translationResultSummary.replyPreview }}
          </p>
        </div>

        <div v-if="translationStepRows.length" class="hash-table-wrap">
          <table class="hash-table">
            <thead>
              <tr>
                <th>步骤</th>
                <th>状态</th>
                <th>耗时</th>
                <th>说明</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(item, idx) in translationStepRows" :key="`${item.step}-${idx}`">
                <td>{{ item.label }}</td>
                <td>
                  <span :class="item.status === 'passed' ? 'chip-ok' : 'chip-bad'">
                    {{ item.status === "passed" ? "通过" : "失败" }}
                  </span>
                </td>
                <td>{{ item.elapsedSec !== null ? `${item.elapsedSec}s` : "-" }}</td>
                <td>{{ item.message || "-" }}</td>
              </tr>
            </tbody>
          </table>
        </div>

        <details v-if="translationResult" class="raw-details">
          <summary>查看原始 JSON</summary>
          <pre class="mono" style="margin-top: 8px; white-space: pre-wrap;">{{ stringify(translationResult) }}</pre>
        </details>
      </div>

      <div v-if="TRANSCRIPTION_LITE" class="param-section">
        <div class="param-title">RKNN / RKMPP 硬件自检</div>
        <p class="notice">检查 NPU 设备与运行库，以及可用的 RKMPP 硬件编码器。</p>
        <button type="button" :disabled="loadingHardware" @click="onTestHardware">
          {{ loadingHardware ? "自检中..." : "开始自检" }}
        </button>
        <div v-if="hardwareResult?.rknn" class="debug-result-card">
          <p class="notice">RKNN NPU {{ hardwareResult.rknn.ok ? "通过" : "失败" }}</p>
          <p class="notice">RKMPP 可用编码 {{ (hardwareResult.rkmpp_codecs || []).join("、") || "无" }}</p>
          <ul v-if="hardwareResult.errors?.length">
            <li v-for="error in hardwareResult.errors" :key="error">{{ error }}</li>
          </ul>
          <details class="raw-details">
            <summary>查看探测详情</summary>
            <pre class="mono" style="white-space: pre-wrap;">{{ stringify(hardwareResult) }}</pre>
          </details>
        </div>
        <p v-if="hardwareError" class="notice" style="color: var(--accent-2);">{{ hardwareError }}</p>
      </div>
    </div>
  </div>
</template>

<script setup>
import { TRANSCRIPTION_LITE } from "../../constants/edition";
import { computed, ref, watch } from "vue";

const props = defineProps({
  loadingModel: {
    type: Boolean,
    required: true,
  },
  transcriptionConfig: {
    type: Object,
    default: () => ({}),
  },
  modelError: {
    type: String,
    required: true,
  },
  modelResult: {
    type: [Object, Array, String, Number, Boolean],
    default: null,
  },
  modelSteps: {
    type: Array,
    default: () => [],
  },
  loadingTranslation: {
    type: Boolean,
    required: true,
  },
  translationError: {
    type: String,
    required: true,
  },
  translationResult: {
    type: [Object, Array, String, Number, Boolean],
    default: null,
  },
  onTestModel: {
    type: Function,
    required: true,
  },
  onTestTranslation: {
    type: Function,
    required: true,
  },
  loadingHardware: Boolean,
  hardwareError: String,
  hardwareResult: Object,
  onTestHardware: Function,
});

const selectedModelId = ref("");

const modelTargetOptions = computed(() => {
  const cfg = props.transcriptionConfig || {};
  const transcription = cfg.transcription || {};
  const known = Array.isArray(transcription.allowed_models) ? transcription.allowed_models : [];
  return Array.from(
    new Set(
      [transcription.active_model, ...known]
        .map((item) => String(item || "").trim().toLowerCase())
        .filter((item) => item.length > 0)
    )
  ).sort();
});

const _ensureSelection = () => {
  const options = modelTargetOptions.value;
  if (!options.length) {
    selectedModelId.value = "";
    return;
  }

  const hasCurrent = options.some((item) => item === selectedModelId.value);
  if (hasCurrent) return;

  const cfg = props.transcriptionConfig || {};
  const transcription = cfg.transcription || {};
  const modelId = String(transcription.active_model || "").trim().toLowerCase();
  selectedModelId.value = options.includes(modelId) ? modelId : options[0];
};

watch(
  () => modelTargetOptions.value.join("|"),
  () => _ensureSelection(),
  { immediate: true }
);

watch(
  () => JSON.stringify((props.transcriptionConfig || {}).transcription || {}),
  () => _ensureSelection()
);

const triggerModelTest = () => {
  const modelId = String(selectedModelId.value || "").trim().toLowerCase();
  if (!modelId) return;
  props.onTestModel({
    backend: "whisper",
    modelId,
  });
};

const asObject = (value) => {
  if (!value || Array.isArray(value) || typeof value !== "object") return null;
  return value;
};

const modelResultSummary = computed(() => {
  const payload = asObject(props.modelResult);
  if (!payload) return null;
  const steps = Array.isArray(payload.steps) ? payload.steps : [];
  const fileStep = steps.find((item) => String(item?.name || "").toLowerCase() === "files") || {};
  const warmupStep = steps.find((item) => String(item?.name || "").toLowerCase() === "warmup") || {};
  const fileChecks = Array.isArray(fileStep.checks) ? fileStep.checks : [];
  const filePassed = fileChecks.filter((item) => String(item?.status || "").toLowerCase() === "passed").length;
  const fileTotal = fileChecks.length;
  return {
    ok: Boolean(payload.ok),
    backend: String(payload.backend || "-"),
    modelId: String(payload.model_id || "-"),
    mode: String(payload.mode || "-"),
    message: String(payload.message || payload.error || (payload.ok ? "执行成功" : "执行失败")),
    device: String(warmupStep.device || ""),
    fp16: typeof warmupStep.fp16 === "boolean" ? (warmupStep.fp16 ? "是" : "否") : "",
    elapsedSec: Number.isFinite(Number(warmupStep.elapsed_sec)) ? Number(warmupStep.elapsed_sec) : null,
    filePassed,
    fileTotal,
  };
});

const modelFileChecks = computed(() => {
  const payload = asObject(props.modelResult);
  if (!payload) return [];
  const steps = Array.isArray(payload.steps) ? payload.steps : [];
  const fileStep = steps.find((item) => String(item?.name || "").toLowerCase() === "files") || {};
  return Array.isArray(fileStep.checks) ? fileStep.checks : [];
});

const shortFile = (path) => {
  const safe = String(path || "").trim();
  if (!safe) return "-";
  const parts = safe.split("/");
  return parts[parts.length - 1] || safe;
};

const _translationStepLabel = (name) => {
  const key = String(name || "").trim().toLowerCase();
  if (key === "chat") return "对话测试";
  return key || "-";
};

const translationStepRows = computed(() => {
  const payload = asObject(props.translationResult);
  if (!payload) return [];
  const steps = Array.isArray(payload.steps) ? payload.steps : [];
  return steps.map((item) => ({
    step: String(item.step || ""),
    label: _translationStepLabel(item.step),
    status: String(item.status || "").trim().toLowerCase() === "passed" ? "passed" : "failed",
    elapsedSec: Number.isFinite(Number(item.elapsed_sec)) ? Number(item.elapsed_sec) : null,
    message: String(item.message || item.speed_grade || item.reply_preview || ""),
  }));
});

const translationResultSummary = computed(() => {
  const payload = asObject(props.translationResult);
  if (!payload) return null;
  const steps = translationStepRows.value;
  const chatStep = (Array.isArray(payload.steps) ? payload.steps : []).find(
    (item) => String(item?.step || "").toLowerCase() === "chat"
  ) || {};
  const elapsedFromRoot = Number.isFinite(Number(payload.elapsed_sec)) ? Number(payload.elapsed_sec) : null;
  const elapsedFromChat = Number.isFinite(Number(chatStep.elapsed_sec)) ? Number(chatStep.elapsed_sec) : null;
  const speedGrade = String(chatStep.speed_grade || payload.speed_grade || "").trim();
  const replyPreview = String(chatStep.reply_preview || payload.reply_preview || "").trim();
  const message = String(payload.error || (payload.ok ? "翻译源测试通过" : "翻译源测试失败")).trim();
  const statusOk = Boolean(payload.ok);
  return {
    ok: statusOk,
    provider: String(payload.provider || "-") === "openai_compatible" ? "OpenAI 兼容" : String(payload.provider || "-"),
    elapsedSec: elapsedFromRoot ?? elapsedFromChat,
    speedGrade,
    replyPreview,
    message: message || (statusOk ? "翻译源测试通过" : "翻译源测试失败"),
    stepCount: steps.length,
  };
});

const toStatusLabel = (status) => {
  const key = String(status || "").trim().toLowerCase();
  if (key === "running") return "进行中";
  if (key === "passed") return "通过";
  if (key === "failed") return "失败";
  return "等待";
};

const stringify = (value) => JSON.stringify(value || {}, null, 2);
</script>

<style scoped>
.debug-step-list {
  display: grid;
  grid-template-columns: 1fr;
  gap: 8px;
  margin-top: 10px;
}

.debug-step-item {
  border: 1px solid var(--panel-border);
  border-left-width: 3px;
  border-radius: 6px;
  padding: 8px 10px;
  background: color-mix(in srgb, var(--panel-bg) 84%, transparent);
}

.debug-step-item.is-running {
  border-left-color: var(--accent);
}

.debug-step-item.is-passed {
  border-left-color: #39b86f;
}

.debug-step-item.is-failed {
  border-left-color: var(--accent-2);
}

.debug-step-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  font-size: 13px;
}

.debug-result-card {
  margin-top: 10px;
  border: 1px solid var(--panel-border);
  border-radius: 6px;
  padding: 10px;
  background: color-mix(in srgb, var(--panel-bg) 88%, transparent);
}

.debug-result-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px 12px;
}

.debug-kv {
  display: flex;
  align-items: baseline;
  gap: 8px;
  font-size: 12px;
}

.debug-kv span {
  opacity: 0.75;
}

.debug-kv strong.ok {
  color: #39b86f;
}

.debug-kv strong.bad {
  color: var(--accent-2);
}

.hash-table-wrap {
  margin-top: 10px;
  overflow-x: auto;
  border: 1px solid var(--panel-border);
  border-radius: 6px;
}

.hash-table {
  width: 100%;
  border-collapse: collapse;
  min-width: 640px;
  font-size: 12px;
}

.hash-table th,
.hash-table td {
  border-bottom: 1px solid var(--panel-border);
  text-align: left;
  vertical-align: top;
  padding: 6px 8px;
}

.hash-table tr:last-child td {
  border-bottom: none;
}

.chip-ok {
  color: #39b86f;
}

.chip-bad {
  color: var(--accent-2);
}

.hash-meta {
  display: block;
  margin-top: 2px;
  opacity: 0.75;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", "Courier New", monospace;
}

.raw-details {
  margin-top: 10px;
}
</style>
