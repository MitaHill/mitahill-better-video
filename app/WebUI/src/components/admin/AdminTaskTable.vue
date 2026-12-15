<template>
  <div class="panel admin-card">
    <div class="status-row admin-head-row">
      <h2>任务状态总览</h2>
      <div class="inline-grid two admin-filters">
        <select :value="statusFilter" @change="onFilterChange">
          <option value="">全部状态</option>
          <option value="PENDING">排队中</option>
          <option value="PROCESSING">处理中</option>
          <option value="COMPLETED">已完成</option>
          <option value="FAILED">失败</option>
        </select>
        <button class="secondary" :disabled="loading" @click="onRefresh">{{ loading ? "刷新中..." : "刷新" }}</button>
      </div>
    </div>

    <div class="admin-table-wrap">
      <table class="admin-table">
        <thead>
          <tr>
            <th>操作</th>
            <th>批次/任务ID</th>
            <th>类别</th>
            <th>状态</th>
            <th>进度</th>
            <th>客户端IP</th>
            <th>创建时间</th>
            <th>更新时间</th>
            <th>消息</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="task in tableRows" :key="task.row_key" :class="rowClass(task)">
            <td>
              <button
                v-if="task.is_batch && canCancel(task.status)"
                type="button"
                :disabled="loading || taskActionLoading(task.batch_id)"
                @click="confirmCancelBatch(task.batch_id)"
              >
                {{ taskActionLoading(task.batch_id) ? "取消中..." : "取消" }}
              </button>
              <button
                v-else-if="task.is_batch && canDelete(task.status)"
                type="button"
                :disabled="loading || taskActionLoading(task.batch_id)"
                @click="confirmDeleteBatch(task.batch_id)"
              >
                {{ taskActionLoading(task.batch_id) ? "删除中..." : "删除" }}
              </button>
              <button
                v-else-if="!task.is_batch && task.status === 'PAUSED'"
                type="button"
                :disabled="loading || taskActionLoading(task.task_id)"
                @click="onResumeTask(task.task_id)"
              >
                {{ taskActionLoading(task.task_id) ? "放行中…" : "确认放行" }}
              </button>
              <button
                v-else-if="!task.is_batch && canCancel(task.status)"
                type="button"
                :disabled="loading || taskActionLoading(task.task_id)"
                @click="onCancelTask(task.task_id)"
              >
                {{ taskActionLoading(task.task_id) ? "取消中..." : "取消" }}
              </button>
              <button
                v-else-if="!task.batch_id && canDelete(task.status)"
                type="button"
                :disabled="loading || taskActionLoading(task.task_id)"
                @click="confirmDelete(task.task_id)"
              >
                {{ taskActionLoading(task.task_id) ? "删除中..." : "删除" }}
              </button>
              <span v-else>-</span>
            </td>
            <td class="mono">
              <span class="admin-task-id-cell">
                <button
                  v-if="task.is_batch"
                  type="button"
                  class="secondary admin-batch-toggle"
                  @click="toggleBatch(task)"
                >
                  {{ isBatchExpanded(task) ? "▾" : "▸" }}
                </button>
                <span v-if="task.is_child" class="admin-child-branch"></span>
                <button
                  type="button"
                  class="admin-task-id-main"
                  title="点击复制"
                  @click="copyTaskId(task.task_id)"
                >
                  {{ task.task_id }}
                </button>
                <span v-if="task.is_batch" class="admin-row-badge">批次</span>
                <span v-else-if="task.is_child" class="admin-row-badge admin-row-badge--child">属于 {{ task.batch_id }}</span>
                <span v-else class="admin-row-badge admin-row-badge--single">单任务</span>
                <span v-if="copiedTaskId === task.task_id" class="admin-row-badge admin-row-badge--copied">已复制</span>
              </span>
            </td>
            <td>{{ task.task_category || "-" }}</td>
            <td>
              <span v-if="['PAUSED', 'SKIPPED'].includes(task.status)" :class="['status-pill', resolveStatusClass(task)]">
                {{ statusText(task.status) }}
              </span>
              <span v-else>{{ statusText(task.status) }}</span>
            </td>
            <td>{{ task.progress ?? 0 }}%</td>
            <td class="mono">{{ task.client_ip || "unknown" }}</td>
            <td>{{ formatDateTimeToSecond(task.created_at) }}</td>
            <td>{{ formatDateTimeToSecond(task.updated_at) }}</td>
            <td>{{ task.message || "-" }}</td>
          </tr>
          <tr v-if="!tableRows.length">
            <td colspan="9" class="notice">暂无任务记录</td>
          </tr>
        </tbody>
      </table>
    </div>

    <p v-if="error" class="notice" style="color: var(--accent-2); margin-top: 10px;">{{ error }}</p>
  </div>
</template>

<script setup>
import { computed, reactive } from "vue";
import { resolveStatusClass, statusText } from "../../composables/workbench/statusViewBuilders";
import { formatDateTimeToSecond } from "./formatDateTime";

const props = defineProps({
  tasks: {
    type: Array,
    required: true,
  },
  batches: {
    type: Array,
    default: () => [],
  },
  statusFilter: {
    type: String,
    required: true,
  },
  loading: {
    type: Boolean,
    required: true,
  },
  error: {
    type: String,
    required: true,
  },
  onRefresh: {
    type: Function,
    required: true,
  },
  onResumeTask: {
    type: Function,
    required: true,
  },
  onCancelTask: {
    type: Function,
    required: true,
  },
  onCancelBatch: {
    type: Function,
    required: true,
  },
  onDeleteTask: {
    type: Function,
    required: true,
  },
  onDeleteBatch: {
    type: Function,
    required: true,
  },
  taskActionLoading: {
    type: Function,
    default: () => false,
  },
});

const emit = defineEmits(["update:statusFilter"]);
const expandedBatches = reactive({});
const copiedState = reactive({ taskId: "", timer: null });

const taskMap = computed(() => {
  const map = {};
  for (const task of props.tasks) {
    map[task.task_id] = task;
  }
  return map;
});

const tableRows = computed(() => {
  const rows = [];
  const batchedTaskIds = new Set();

  for (const batch of props.batches) {
    /*
     * 批次作为第一层展示
     * 子任务只在展开后插入，避免和单任务混在一起
     */
    rows.push({
      ...batch,
      row_key: `batch-${batch.batch_id}`,
      is_batch: true,
      task_id: batch.batch_id,
    });
    for (const child of batch.children || []) {
      batchedTaskIds.add(child.task_id);
    }
    if (!isBatchExpanded(batch)) continue;
    for (const child of batch.children || []) {
      const fullTask = taskMap.value[child.task_id] || {};
      rows.push({
        ...child,
        ...fullTask,
        row_key: `batch-${batch.batch_id}-task-${child.task_id}`,
        is_child: true,
        batch_id: batch.batch_id,
        task_id: child.task_id,
        task_category: fullTask.task_category || child.task_category || batch.task_category,
        status: fullTask.status || child.status,
        progress: fullTask.progress ?? child.progress ?? 0,
        message: fullTask.message || child.message || child.item_label || "-",
      });
    }
  }

  for (const task of props.tasks) {
    if (task.batch_id || batchedTaskIds.has(task.task_id)) continue;
    rows.push({ ...task, row_key: `task-${task.task_id}` });
  }
  return rows;
});

const rowClass = (task) => ({
  "admin-task-row--batch": task.is_batch,
  "admin-task-row--child": task.is_child,
  "admin-task-row--single": !task.is_batch && !task.is_child,
});

const onFilterChange = (event) => {
  emit("update:statusFilter", event.target.value);
};

const canCancel = (status) => {
  const raw = String(status || "").toUpperCase();
  return raw === "PENDING" || raw === "PROCESSING";
};

const canDelete = (status) => {
  const raw = String(status || "").toUpperCase();
  return raw === "COMPLETED" || raw === "FAILED";
};

const isBatchExpanded = (batch) => expandedBatches[batch.batch_id] ??
  Boolean(batch.children?.some((child) => child.status === "PAUSED"));

const toggleBatch = (batch) => {
  expandedBatches[batch.batch_id] = !isBatchExpanded(batch);
};

const copiedTaskId = computed(() => copiedState.taskId);

const copyTaskId = async (taskId) => {
  const text = String(taskId || "").trim();
  if (!text) return;
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
    } else {
      // 部分旧浏览器或非 HTTPS 环境没有 Clipboard API
      const input = document.createElement("textarea");
      input.value = text;
      input.setAttribute("readonly", "");
      input.style.position = "fixed";
      input.style.opacity = "0";
      document.body.appendChild(input);
      input.select();
      document.execCommand("copy");
      document.body.removeChild(input);
    }
    copiedState.taskId = text;
    if (copiedState.timer) {
      window.clearTimeout(copiedState.timer);
    }
    copiedState.timer = window.setTimeout(() => {
      copiedState.taskId = "";
      copiedState.timer = null;
    }, 1200);
  } catch (_err) {
    window.prompt("复制失败，请手动复制任务 ID", text);
  }
};

const confirmDelete = (taskId) => {
  if (!window.confirm(`确认删除任务 ${taskId}？相关文件和数据库记录将被永久删除。`)) return;
  props.onDeleteTask(taskId);
};

const confirmCancelBatch = (batchId) => {
  if (!window.confirm(`确认取消批次 ${batchId}？该批次下排队中和处理中的任务将被标记为取消。`)) return;
  props.onCancelBatch(batchId);
};

const confirmDeleteBatch = (batchId) => {
  if (!window.confirm(`确认删除批次 ${batchId}？该批次下所有任务文件和数据库记录将被永久删除。`)) return;
  props.onDeleteBatch(batchId);
};
</script>

<style scoped>
.admin-table .status-pill {
  padding: 3px 7px;
  white-space: nowrap;
}
</style>
