import { computed, reactive, ref } from "vue";
import { io } from "socket.io-client";
import { buildParamRows, buildProgressDetails, resolveStatusClass } from "./statusViewBuilders.js";
import { requestTaskResume } from "./utils.js";

const SOCKET_RETRY_LIMIT = 3;
const SOCKET_RETRY_DELAY_MS = 30000;

export const useWorkbenchStatus = ({ parseJsonSafe }) => {
  const taskIds = ref([]);
  const statusQuery = ref("");
  const status = ref(null);
  const statusError = ref("");
  const resumePending = reactive(new Set());

  const preview = reactive({
    original: "",
    upscaled: "",
    originalKey: 0,
    upscaledKey: 0,
  });

  const live = reactive({
    gpu: null,
    stage: "",
    itemIndex: 0,
    itemCount: 0,
    itemLabel: "",
    unitDone: 0,
    unitTotal: 0,
    unitLabel: "",
    updatedAtMs: 0,
    segmentIndex: 0,
    segmentCount: 0,
    totalFrame: 0,
    totalFrames: 0,
    segmentFrame: 0,
    segmentTotal: 0,
  });

  const lastPreviewId = ref("");
  const lastPreviewFrame = ref(0);

  let socket = null;
  let socketErrorShown = false;
  let connectErrorCount = 0;

  const toNumber = (value, fallback = 0) => {
    const numeric = Number(value);
    return Number.isFinite(numeric) ? numeric : fallback;
  };

  const toNullableNumber = (value) => {
    const numeric = Number(value);
    return Number.isFinite(numeric) ? numeric : null;
  };

  const normalizeTaskId = (value) => String(value || "").replace(/\D+/g, "").slice(0, 4);
  const isBatchId = (value) => {
    const numeric = Number(value);
    // 95xx-99xx 是批次号，查询时走批次接口
    return Number.isInteger(numeric) && numeric >= 9500 && numeric <= 9999;
  };

  const normalizeServerTimestamp = (value) => {
    const raw = String(value || "").trim();
    if (!raw) return "";
    if (/[zZ]$|[+-]\d{2}:\d{2}$/.test(raw)) return raw;
    if (/^\d{4}-\d{2}-\d{2}T/.test(raw)) return `${raw}Z`;
    if (/^\d{4}-\d{2}-\d{2} /.test(raw)) return `${raw.replace(" ", "T")}Z`;
    return raw;
  };

  const parseUpdatedAtMs = (value) => {
    if (!value) return 0;
    const parsed = Date.parse(normalizeServerTimestamp(value));
    return Number.isFinite(parsed) ? parsed : 0;
  };

  const resetLive = () => {
    live.gpu = null;
    live.stage = "";
    live.itemIndex = 0;
    live.itemCount = 0;
    live.itemLabel = "";
    live.unitDone = 0;
    live.unitTotal = 0;
    live.unitLabel = "";
    live.updatedAtMs = 0;
    live.segmentIndex = 0;
    live.segmentCount = 0;
    live.totalFrame = 0;
    live.totalFrames = 0;
    live.segmentFrame = 0;
    live.segmentTotal = 0;
  };

  const inferItemCountFromStatus = (task) => {
    const category = String(task?.task_params?.task_category || "").trim().toLowerCase();
    if (category === "convert") {
      return Array.isArray(task?.task_params?.video_files) ? task.task_params.video_files.length : 0;
    }
    if (category === "transcribe") {
      return Array.isArray(task?.task_params?.media_files) ? task.task_params.media_files.length : 0;
    }
    return 0;
  };

  const syncLiveFromStatus = (task) => {
    if (!task) return;
    const category = String(task?.task_params?.task_category || "").trim().toLowerCase();
    const taskProgress = task?.task_progress || {};
    const segmentProgress = task?.segment_progress || {};
    const gpuLive = task?.gpu_live || {};

    live.updatedAtMs = parseUpdatedAtMs(task.updated_at) || live.updatedAtMs;
    live.totalFrames = toNumber(taskProgress.total_frames, live.totalFrames);
    const currentGpu = toNullableNumber(gpuLive.utilization_gpu);
    if (currentGpu !== null) {
      live.gpu = currentGpu;
    }

    if (!live.itemCount) {
      live.itemCount = toNumber(taskProgress.total_segments, 0) || inferItemCountFromStatus(task);
    }
    if (!live.itemLabel && live.itemCount) {
      live.itemLabel = category === "enhance" ? "分段" : "文件";
    }

    if (category === "enhance") {
      live.itemIndex = toNumber(segmentProgress.segment_index, live.itemIndex);
      live.unitDone = toNumber(segmentProgress.last_done_frame, live.unitDone);
      live.unitTotal = toNumber(segmentProgress.total_frames, live.unitTotal);
      live.unitLabel = live.unitTotal ? "帧" : live.unitLabel;
      live.segmentIndex = live.itemIndex;
      live.segmentCount = live.itemCount;
      live.segmentFrame = live.unitDone;
      live.segmentTotal = live.unitTotal;
    }
  };

  const isPreviewSupported = computed(() => {
    if (status.value?.is_batch || ["gate", "condition"].includes(status.value?.task_category)) return false;
    const category = status.value?.task_params?.task_category || "";
    return category !== "convert" && category !== "transcribe";
  });

  const resolution = computed(() => {
    if (!status.value?.video_info) return "?";
    const w = status.value.video_info.width || "?";
    const h = status.value.video_info.height || "?";
    if (w === "?" && h === "?") return "-";
    return `${w}x${h}`;
  });

  const paramRows = computed(() => buildParamRows(status.value));
  const statusClass = computed(() => resolveStatusClass(status.value));
  const progressDetails = computed(() => buildProgressDetails());

  let fetchRequestSeq = 0;
  let previewSeq = { original: 0, upscaled: 0 };

  const swapPreview = (kind, url, expectedTaskId = "") => {
    const taskId = expectedTaskId || String(status.value?.task_id || statusQuery.value || "");
    const seq = (previewSeq[kind] || 0) + 1;
    previewSeq[kind] = seq;
    const img = new Image();
    img.onload = () => {
      const currentTaskId = String(status.value?.task_id || statusQuery.value || "");
      if (previewSeq[kind] !== seq || (taskId && currentTaskId !== taskId)) {
        return;
      }
      if (kind === "original") {
        preview.original = url;
        preview.originalKey += 1;
      } else {
        preview.upscaled = url;
        preview.upscaledKey += 1;
      }
    };
    img.src = url;
  };

  const joinRoom = (taskId = statusQuery.value) => {
    if (socket && taskId) {
      socket.emit("join", { task_id: taskId });
    }
  };

  const fetchStatus = async () => {
    statusError.value = "";
    const targetId = statusQuery.value;
    if (!targetId) {
      statusError.value = "请输入 4 位数字任务 ID。";
      return;
    }
    if (targetId.length !== 4) {
      statusError.value = "任务 ID 必须是 4 位数字。";
      return;
    }

    const reqSeq = ++fetchRequestSeq;
    try {
      const endpoint = isBatchId(targetId) ? `/api/batches/${targetId}` : `/api/tasks/${targetId}`;
      const res = await fetch(endpoint);
      if (reqSeq !== fetchRequestSeq) return;
      if (!res.ok) {
        const err = await parseJsonSafe(res);
        if (reqSeq !== fetchRequestSeq) return;
        if (res.status === 404 || err.error_code === "task_not_found" || err.error_code === "batch_not_found") {
          throw new Error(err.hint || "没有找到这个任务。请确认 4 位任务 ID 是否正确，或该任务已经被系统清理。");
        }
        throw new Error(err.error || "查询任务状态失败，请稍后重试。");
      }

      const payload = await parseJsonSafe(res);
      if (reqSeq !== fetchRequestSeq) return;
      status.value = payload;
      if (lastPreviewId.value !== targetId) {
        preview.original = "";
        preview.upscaled = "";
        preview.originalKey = 0;
        preview.upscaledKey = 0;
        lastPreviewId.value = targetId;
        lastPreviewFrame.value = 0;
        resetLive();
      }
      syncLiveFromStatus(status.value);

      joinRoom(targetId);

      if (isPreviewSupported.value) {
        const ts = Date.now();
        swapPreview("original", `/api/tasks/${targetId}/preview/original?ts=${ts}`, targetId);
        swapPreview("upscaled", `/api/tasks/${targetId}/preview/upscaled?ts=${ts}`, targetId);
      }
    } catch (error) {
      if (reqSeq !== fetchRequestSeq) return;
      status.value = null;
      statusError.value = error.message;
    }
  };

  const resumeTask = async (taskId) => {
    const displayedId = status.value?.task_id;
    if (!taskId || resumePending.has(taskId)) return;
    resumePending.add(taskId);
    statusError.value = "";
    try {
      await requestTaskResume(taskId, parseJsonSafe);
      if (statusQuery.value === displayedId) await fetchStatus();
    } catch (error) {
      if (statusQuery.value === displayedId) statusError.value = error.message;
    } finally {
      resumePending.delete(taskId);
    }
  };

  const downloadResult = () => {
    const displayed = status.value;
    const targetId = String(displayed?.batch_id || displayed?.task_id || statusQuery.value || "").trim();
    if (!targetId) return;
    const isBatch = displayed ? Boolean(displayed.is_batch || displayed.batch_id) : isBatchId(targetId);
    const endpoint = isBatch ? `/api/batches/${targetId}/result` : `/api/tasks/${targetId}/result`;
    window.location.href = endpoint;
  };

  const setStatusQuery = (value) => {
    const nextValue = normalizeTaskId(value);
    if (nextValue !== statusQuery.value) {
      resetLive();
      lastPreviewFrame.value = 0;
    }
    statusQuery.value = nextValue;
  };

  const onFrame = (payload) => {
    if (!payload || payload.task_id !== statusQuery.value) return;

    if (payload.is_batch) {
      /*
       * 批次没有自己的 Worker
       * 这里直接接收服务端聚合后的子任务进度
       */
      status.value = payload;
      live.stage = String(payload.status || "").trim().toLowerCase();
      live.updatedAtMs = parseUpdatedAtMs(payload.updated_at) || Date.now();
      live.itemCount = Array.isArray(payload.children) ? payload.children.length : 0;
      live.itemIndex = Array.isArray(payload.children) ? payload.children.filter((item) => item.status === "COMPLETED").length : 0;
      live.itemLabel = "子任务";
      return;
    }

    const category = String(payload.task_category || status.value?.task_params?.task_category || "").trim().toLowerCase();
    const nextGpu = toNullableNumber(payload.gpu_util);
    if (nextGpu !== null) {
      live.gpu = nextGpu;
    }
    live.stage = String(payload.stage || "").trim().toLowerCase() || live.stage;
    live.updatedAtMs = parseUpdatedAtMs(payload.updated_at) || Date.now();
    live.itemIndex = toNumber(payload.item_index ?? payload.segment_index, live.itemIndex);
    live.itemCount = toNumber(payload.item_count ?? payload.segment_count, live.itemCount);
    live.itemLabel =
      String(payload.item_label || "").trim() ||
      live.itemLabel ||
      (live.itemCount ? (category === "enhance" ? "分段" : "文件") : "");
    live.unitDone = toNumber(payload.unit_done ?? payload.segment_frame, live.unitDone);
    live.unitTotal = toNumber(payload.unit_total ?? payload.segment_total, live.unitTotal);
    live.unitLabel = String(payload.unit_label || "").trim() || live.unitLabel || (live.unitTotal ? "帧" : "");
    live.segmentIndex = toNumber(payload.segment_index, live.segmentIndex);
    live.segmentCount = toNumber(payload.segment_count, live.segmentCount);
    live.totalFrame = toNumber(payload.total_frame, live.totalFrame);
    live.totalFrames = toNumber(payload.total_total, live.totalFrames || 0);
    live.segmentFrame = toNumber(payload.segment_frame, live.segmentFrame);
    live.segmentTotal = toNumber(payload.segment_total, live.segmentTotal);

    if (status.value) {
      if (payload.progress !== undefined && payload.progress !== null) {
        status.value.progress = Number(payload.progress) || status.value.progress || 0;
      }
      if (payload.status) {
        status.value.status = String(payload.status || "").trim().toUpperCase();
      }
      if (payload.message) {
        status.value.message = payload.message;
      }
      if (payload.updated_at) {
        status.value.updated_at = payload.updated_at;
      }
      if (payload.total_total) {
        status.value.task_progress ||= {};
        status.value.task_progress.total_frames = toNumber(payload.total_total, status.value.task_progress.total_frames || 0);
      }
      if (payload.segment_index || payload.segment_count || payload.segment_frame || payload.segment_total) {
        status.value.segment_progress ||= {};
        status.value.segment_progress.segment_index = live.segmentIndex;
        status.value.segment_progress.last_done_frame = live.segmentFrame;
        status.value.segment_progress.total_frames = live.segmentTotal;
      }
    }

    if (payload.preview_frame && isPreviewSupported.value) {
      const nextFrame = Number(payload.preview_frame) || 0;
      const shouldReset = payload.preview_reset === true;
      if (shouldReset || nextFrame >= lastPreviewFrame.value) {
        lastPreviewFrame.value = nextFrame;
        swapPreview("original", `/api/tasks/${payload.task_id}/preview/original?v=${nextFrame}`);
        swapPreview("upscaled", `/api/tasks/${payload.task_id}/preview/upscaled?v=${nextFrame}`);
      }
    }
  };

  const showSocketError = () => {
    if (socketErrorShown) return;
    socketErrorShown = true;
    const message = "实时连接失败，已重试 3 次。请检查网络或刷新页面后重试。";
    statusError.value = message;
    window.alert(message);
  };

  const initRealtime = () => {
    socket = io({
      reconnectionAttempts: SOCKET_RETRY_LIMIT,
      reconnectionDelay: SOCKET_RETRY_DELAY_MS,
      reconnectionDelayMax: SOCKET_RETRY_DELAY_MS,
      timeout: 10000,
    });
    socket.on("connect", () => {
      connectErrorCount = 0;
      socketErrorShown = false;
      joinRoom();
    });
    socket.on("connect_error", () => {
      connectErrorCount += 1;
      if (connectErrorCount > SOCKET_RETRY_LIMIT) {
        showSocketError();
      }
    });
    socket.io.on("reconnect_failed", showSocketError);
    socket.on("frame", onFrame);
  };

  const disposeRealtime = () => {
    if (socket) {
      socket.close();
      socket = null;
    }
  };

  return {
    taskIds,
    statusQuery,
    status,
    statusError,
    preview,
    live,
    isPreviewSupported,
    resolution,
    paramRows,
    statusClass,
    progressDetails,
    fetchStatus,
    resumeTask,
    resumePending,
    downloadResult,
    joinRoom,
    setStatusQuery,
    initRealtime,
    disposeRealtime,
  };
};
