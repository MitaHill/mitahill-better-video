import { computed, shallowRef } from "vue";

export const mapNodeRuntime = (payload) => {
  const taskNodes = new Map(Object.entries(payload?.node_task_map ?? {}).map(([node, task]) => [String(task), node]));
  const nodes = Object.create(null);
  for (const child of payload?.children ?? []) {
    const taskId = String(child.task_id);
    const id = child.node_id || taskNodes.get(taskId) || (payload.legacy && taskId);
    if (!id) continue;
    nodes[id] = {
      taskId,
      status: child.status ?? "PENDING",
      progress: Math.min(100, Math.max(0, Number(child.progress) || 0)),
      stage: child.stage ?? "",
      message: child.message ?? "",
      unitDone: child.unit_done ?? 0,
      unitTotal: child.unit_total ?? 0,
      unitLabel: child.unit_label ?? "",
      resultAvailable: Boolean(child.result_available),
      retryCount: child.retry_count ?? 0,
      maxRetries: child.max_retries ?? 0,
      conditionResult: child.condition_result ?? null,
    };
  }
  return nodes;
};

export const useWorkflowRuntime = () => {
  const batch = shallowRef(null);
  const activeChainId = computed(() => String(batch.value?.batch_id ?? ""));
  const activeRunId = computed(() => batch.value?.run_id ?? null);
  const nodeRuntime = computed(() => mapNodeRuntime(batch.value));
  const outputs = computed(() => Object.fromEntries(
    (batch.value?.output_nodes ?? []).map((item) => [item.node_id, item])
  ));

  const bind = (canvas) => { batch.value = canvas; };
  const onFrame = (payload) => {
    if (!activeChainId.value || String(payload?.batch_id ?? payload?.task_id) !== activeChainId.value ||
        (payload.run_id ?? null) !== activeRunId.value) return false;
    // 批次广播包含完整子任务列表，重试时必须允许进度、单位数回到零。
    batch.value = { ...batch.value, ...payload };
    return true;
  };

  return { activeChainId, activeRunId, batch, nodeRuntime, outputs, bind, onFrame };
};
