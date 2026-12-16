const poolFull = (capacity = 41) => new Error(
  `工作流编号已满（${capacity}/${capacity}），请前往管理中心删除不再需要的工作流后重试。当前草稿已保留。`
);

export const submitChainTask = async ({ chain, parseJsonSafe, taskIds, setStatusQuery }) => {
  const payload = chain.buildChainPayload();
  const check = await fetch("/api/chains/pool-status");
  const pool = await parseJsonSafe(check);
  if (!check.ok) throw new Error(pool.error || "无法检查工作流编号余量，请稍后重试。");
  if (pool.available === 0 || pool.used >= pool.capacity) throw poolFull(pool.capacity);

  const data = new FormData();
  if (payload.files && typeof payload.files === "object") {
    for (const [nodeId, file] of Object.entries(payload.files)) {
      data.append("files", file);
      data.append("file_node_ids", nodeId);
    }
  } else {
    data.append("file", payload.file);
  }
  data.append("graph", JSON.stringify(payload.graph));
  data.append("canvas_snapshot", JSON.stringify(payload.canvas_snapshot));
  const response = await fetch("/api/chains", { method: "POST", body: data });
  const body = await parseJsonSafe(response);
  if (response.status === 409) throw poolFull(body.capacity);
  if (!response.ok) throw new Error(body.error || "提交失败，请稍后重试。");

  taskIds.value = body.task_ids || [];
  setStatusQuery(body.chain_id);
  chain.openChain(body.chain_id);
};
