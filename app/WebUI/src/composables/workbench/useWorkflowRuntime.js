import { computed, shallowRef } from "vue";

const activeStatuses = new Set(["PENDING", "PROCESSING", "PAUSED"]);

export const selectRunAction = (actions) => {
  if (actions?.retry_failed?.available) return "retry_failed";
  if (actions?.rerun?.available) return "rerun";
  if (actions?.rerun?.reason_code === "missing_input") return "select_file";
  return "run";
};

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
  const runActions = computed(() => batch.value?.run_actions);
  const isActive = computed(() => batch.value?.children?.some((child) => activeStatuses.has(child.status)));
  const nodeRuntime = computed(() => mapNodeRuntime(batch.value));
  const outputs = computed(() => Object.fromEntries(
    (batch.value?.output_nodes ?? []).map((item) => [item.node_id, item])
  ));

  const bind = (canvas) => { batch.value = canvas; };
  const onFrame = (payload) => {
    if (!activeChainId.value || String(payload?.batch_id ?? payload?.task_id) !== activeChainId.value ||
        (payload.run_id ?? null) !== activeRunId.value) return false;
    if (Date.parse(payload.updated_at) < Date.parse(batch.value.updated_at)) return false;
    const currentChildren = new Map((batch.value.children ?? []).map((child) => [child.task_id, child]));
    if (payload.children?.some((child) =>
      Date.parse(child.updated_at) < Date.parse(currentChildren.get(child.task_id)?.updated_at)
    )) return false;
    // 批次广播包含完整子任务列表，重试时状态会回到 PENDING/WAITING 允许清零；
    // 同一轮 PROCESSING 内防止乱序事件或滞后轮询将进度与已完成单位数回退。
    const children = payload.children?.map((child) => {
      const prev = currentChildren.get(child.task_id);
      if (!prev || prev.status !== "PROCESSING" || child.status !== "PROCESSING" ||
          (child.retry_count ?? 0) !== (prev.retry_count ?? 0)) {
        return child;
      }
      const prevStage = prev.stage ?? "";
      const nextStage = child.stage ?? "";
      const sameUnitScope = !prevStage || !nextStage || prevStage === nextStage ||
        child.task_category === "enhance" || (child.unit_label && child.unit_label === prev.unit_label);
      const nextProgress = Math.max(Number(prev.progress) || 0, Number(child.progress) || 0);
      const nextUnitDone = sameUnitScope
        ? Math.max(Number(prev.unit_done) || 0, Number(child.unit_done) || 0)
        : (child.unit_done ?? 0);
      if (nextProgress === (Number(child.progress) || 0) && nextUnitDone === (Number(child.unit_done) || 0)) {
        return child;
      }
      return {
        ...child,
        progress: nextProgress,
        unit_done: nextUnitDone,
        unit_total: Math.max(Number(child.unit_total) || 0, nextUnitDone),
      };
    });
    batch.value = { ...batch.value, ...payload, ...(children ? { children } : {}) };
    return true;
  };

  return { activeChainId, activeRunId, batch, nodeRuntime, outputs, runActions, isActive, bind, onFrame };
};
