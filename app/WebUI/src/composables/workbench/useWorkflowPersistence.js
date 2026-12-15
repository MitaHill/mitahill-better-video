import { ref } from "vue";
import { parseJsonSafe } from "./utils.js";

const draftUrl = "/api/workflow-drafts/current";

const request = async (url, body) => {
  const response = await fetch(url, body && {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const contentType = String(response.headers.get("content-type") || "").toLowerCase();
  if (!contentType.includes("application/json")) {
    throw new Error("工作流服务暂不可用，请稍后重试。");
  }
  const data = await parseJsonSafe(response);
  if (!response.ok) {
    const error = new Error(data.error || "工作流同步失败，请稍后重试。");
    error.conflict = response.status === 409;
    throw error;
  }
  return data;
};

export const splitSnapshot = ({ nodes, edges, viewport, inputMeta }) => ({
  layout: { positions: Object.fromEntries(nodes.map((node) => [node.id, node.position])), viewport },
  definition: JSON.stringify({ nodes: nodes.map(({ position, ...node }) => node), edges, inputMeta }),
});

// 早期批次只有子任务，无法推断分支、参数或原始坐标。
const legacyGraph = (children) => ({
  nodes: children.map((child, index) => ({
    id: child.node_id || child.task_id, kind: child.task_category,
    position: { x: index * 330, y: 80 },
  })),
  edges: [],
});

export const useWorkflowPersistence = ({ graph, runtime, openChain }) => {
  const ready = ref(false);
  const syncError = ref("");
  const legacy = ref(false);
  let current = null;
  let generation = 0;
  let pending = null;
  let timer;
  let draftRevision;

  const save = async (session, snapshot) => {
    const { layout, definition } = splitSnapshot(snapshot);
    const serialized = JSON.stringify(snapshot);
    if (session.saved === serialized || session.conflict || session.legacy) return;
    if (session.id && definition !== session.definition) {
      session.source = session.id;
      session.id = "";
      session.saved = null;
      if (ready.value) {
        runtime.bind(null);
        graph.graphNotice.value = "已从历史工作流创建新草稿，原记录保持不变。";
        openChain("");
      }
    }
    try {
      if (session.id) {
        const result = await request(`/api/chains/${session.id}/layout`, {
          layout, run_id: session.runId, revision: session.revision,
        });
        session.revision = result.revision;
      } else {
        if (draftRevision === undefined) draftRevision = (await request(draftUrl)).draft?.revision ?? null;
        const result = await request(draftUrl, {
          graph: snapshot, revision: draftRevision, source_batch_id: session.source,
        });
        draftRevision = result.revision;
      }
      session.saved = serialized;
      syncError.value = "";
    } catch (error) {
      session.conflict = error.conflict;
      syncError.value = error.conflict
        ? "版本冲突，已暂停自动保存。请先导出工作流文件，再刷新页面。"
        : "自动保存失败，稍后将重试。";
    }
  };

  const flush = () => {
    if (pending || !current || !ready.value) return pending;
    pending = save(current, graph.snapshot()).finally(() => { pending = null; });
    return pending;
  };

  const load = async (id) => {
    // 派生草稿只更新地址，保留本地文件和编辑中的节点。
    if (ready.value && current?.id === id) return;
    const token = ++generation;
    ready.value = false;
    runtime.bind(null);
    if (pending) await pending;
    if (token !== generation) return;
    if (current) {
      pending = save(current, graph.snapshot()).finally(() => { pending = null; });
      await pending;
      if (token !== generation) return;
      if (syncError.value) {
        ready.value = true;
        if (id !== null) openChain(current.id);
        return;
      }
    }
    current = null;
    legacy.value = false;
    syncError.value = "";
    if (id === null) return;

    try {
      const data = await request(id ? `/api/chains/${id}/canvas` : draftUrl);
      if (token !== generation) return;
      const draft = data.draft;
      if (!id) draftRevision = draft?.revision ?? null;
      legacy.value = Boolean(id && data.legacy && !data.submitted_graph);
      const savedGraph = legacy.value ? legacyGraph(data.children) : id ? data.submitted_graph : draft?.graph;
      if (!id && draft === null) {
        graph.setInputFile(null);
        graph.viewport.value = null;
        graph.applyTemplate();
      } else if (!Array.isArray(savedGraph?.nodes) || !Array.isArray(savedGraph.edges) ||
                 !graph.restoreGraph(savedGraph, data.layout, data.input_meta)) {
        throw new Error("工作流快照无效或当前版本不支持，未覆盖原记录。");
      }
      graph.graphNotice.value = legacy.value ? "旧工作流没有画布快照，仅显示子任务状态。" : "";
      const snapshot = graph.snapshot();
      current = {
        id, runId: data.run_id, revision: data.layout_revision,
        legacy: legacy.value, source: draft?.source_batch_id ?? null,
        saved: JSON.stringify(snapshot), definition: splitSnapshot(snapshot).definition,
      };
      if (id) runtime.bind(data);
      ready.value = true;
    } catch (error) {
      if (token === generation) syncError.value = error.message || "读取工作流失败。";
    }
  };

  const start = () => { timer = setInterval(flush, 1000); };
  const stop = () => {
    clearInterval(timer);
    generation++;
    runtime.bind(null);
  };
  return { ready, syncError, legacy, load, flush, start, stop };
};
