import { buildConvertTaskFormData } from "./submitPayloadBuilders/convertPayloadBuilder.js";
import { buildEnhanceTaskFormData } from "./submitPayloadBuilders/enhancePayloadBuilder.js";
import { buildTranscriptionTaskFormData } from "./submitPayloadBuilders/transcriptionPayloadBuilder.js";

export const WORKFLOW_MAX_STEPS = 5;
export const WORKFLOW_MAX_DAG_NODES = 8;

export const NODE_KIND_META = Object.freeze({
  input: { label: "输入媒体", acceptIn: false, outputType: "media" },
  enhance: { label: "超分增强", acceptIn: true, inputType: "media", outputType: "media" },
  convert: { label: "格式转换", acceptIn: true, inputType: "media", outputType: "media" },
  transcribe: { label: "转录翻译", acceptIn: true, inputType: "media", outputType: "subtitle" },
  output: { label: "输出产物", acceptIn: true, inputType: "any", outputType: null },
});

const FILE_KEYS = new Set(["file", "files", "media_files", "watermark_images"]);

const formDataToParams = (formData) => {
  const params = {};
  formData.forEach((value, key) => {
    if (FILE_KEYS.has(key)) return;
    if (typeof File !== "undefined" && value instanceof File) return;
    params[key] = value;
  });
  return params;
};

export const buildNodeStepParams = (node) => {
  const kind = node?.data?.kind;
  const state = node?.data?.state;
  if (!state) return {};
  if (kind === "convert") {
    return formDataToParams(buildConvertTaskFormData(state.convertForm));
  }
  if (kind === "transcribe") {
    return formDataToParams(buildTranscriptionTaskFormData(state.transcribeForm, []));
  }
  return formDataToParams(buildEnhanceTaskFormData(state.enhanceForm));
};

export const hasPathBetween = (edges, startId, targetId) => {
  if (!startId || !targetId) return false;
  if (startId === targetId) return true;
  const adjacency = new Map();
  for (const edge of edges || []) {
    if (!adjacency.has(edge.source)) adjacency.set(edge.source, []);
    adjacency.get(edge.source).push(edge.target);
  }
  const visited = new Set([startId]);
  const queue = [startId];
  while (queue.length) {
    const current = queue.shift();
    for (const next of adjacency.get(current) || []) {
      if (next === targetId) return true;
      if (!visited.has(next)) {
        visited.add(next);
        queue.push(next);
      }
    }
  }
  return false;
};

export const validateConnection = (nodes, edges, connection, { allowBranching = false } = {}) => {
  const sourceId = connection?.source;
  const targetId = connection?.target;
  if (!sourceId || !targetId) return "连接缺少起点或终点。";
  if (sourceId === targetId) return "节点不能连接到自身。";

  const nodeMap = new Map((nodes || []).map((n) => [n.id, n]));
  const sourceNode = nodeMap.get(sourceId);
  const targetNode = nodeMap.get(targetId);
  if (!sourceNode || !targetNode) return "连接的节点不存在。";

  const sourceMeta = NODE_KIND_META[sourceNode.data?.kind];
  const targetMeta = NODE_KIND_META[targetNode.data?.kind];
  if (!sourceMeta?.outputType) return `${sourceMeta?.label || "该节点"}没有输出端口。`;
  if (!targetMeta?.acceptIn) return `${targetMeta?.label || "该节点"}不能作为连线目标。`;

  if (targetMeta.inputType !== "any" && sourceMeta.outputType !== targetMeta.inputType) {
    if (sourceNode.data?.kind === "transcribe") {
      return "转录产出的是字幕，只能连接到输出节点。";
    }
    return `端口类型不兼容：${sourceMeta.label} 无法连接到 ${targetMeta.label}。`;
  }

  const duplicate = (edges || []).some((e) => e.source === sourceId && e.target === targetId);
  if (duplicate) return "这两个节点之间已经存在连接。";

  if (hasPathBetween(edges, targetId, sourceId)) {
    return "不允许形成循环连接。";
  }

  if (!allowBranching && (edges || []).some((e) => e.source === sourceId)) {
    return "当前线性任务链模式每个节点仅支持单路输出。";
  }
  if ((!allowBranching || targetNode.data?.kind !== "output") && (edges || []).some((e) => e.target === targetId)) {
    return "处理节点仅支持单路输入，不能汇合多路输入。";
  }

  return "";
};

const invalidGraph = (error) => ({ error, payload: null, orderedNodeIds: [] });
const isProcessingNode = (node) => ["enhance", "convert", "transcribe"].includes(node.data?.kind);

export const compileGraphToDag = (nodes, edges, file, { isLite = false } = {}) => {
  if (!file) return invalidGraph("请先在「输入媒体」节点选择输入文件。");

  nodes = nodes || [];
  const inputNodes = nodes.filter((node) => node.data?.kind === "input");
  if (inputNodes.length !== 1) {
    return invalidGraph("工作流必须且只能包含一个「输入媒体」节点。");
  }
  const inputId = inputNodes[0].id;
  const nodeMap = new Map(nodes.map((node) => [node.id, node]));
  if (nodes.some((node) => typeof node.id !== "string" || !node.id.trim()) || nodeMap.size !== nodes.length) {
    return invalidGraph("工作流节点必须有非空且唯一的 ID。");
  }

  const processing = nodes.filter(isProcessingNode);
  if (!processing.length) return invalidGraph("请至少添加一个处理节点。");
  if (processing.length > WORKFLOW_MAX_DAG_NODES) {
    return invalidGraph(`一条工作流最多包含 ${WORKFLOW_MAX_DAG_NODES} 个处理节点。`);
  }
  if (processing.some((node) => node.id === "input")) {
    return invalidGraph("处理节点不能使用保留 ID input。");
  }
  if (isLite && processing.some((node) => node.data.kind === "convert")) {
    return invalidGraph("NanoPi M6 版仅支持超分增强与转录翻译节点。");
  }

  const accepted = [];
  const children = new Map(nodes.map((node) => [node.id, []]));
  for (const edge of edges || []) {
    const error = validateConnection(nodes, accepted, edge, { allowBranching: true });
    if (error) return invalidGraph(error);
    accepted.push(edge);
    if (!isProcessingNode(nodeMap.get(edge.target))) continue;

    const source = nodeMap.get(edge.source);
    if (source.data.kind === "convert" && (source.data.state?.convertForm?.convertMode || "transcode") !== "transcode") {
      return invalidGraph("该转换模式会产出多个文件，只能作为分支末步。");
    }
    children.get(edge.source).push(edge.target);
  }

  // 每个处理节点只有一路输入。按层遍历可以同时确定执行顺序和检查可达性。
  const ordered = [inputId];
  const graphEdges = [];
  for (const source of ordered) {
    for (const target of children.get(source)) {
      ordered.push(target);
      graphEdges.push({ source: source === inputId ? "input" : source, target });
    }
  }
  const orderedNodeIds = ordered.slice(1);
  if (orderedNodeIds.length !== processing.length) {
    return invalidGraph("存在未连接到输入媒体的处理节点。");
  }

  const graphNodes = orderedNodeIds.map((id) => {
    const node = nodeMap.get(id);
    return { id, category: node.data.kind, params: buildNodeStepParams(node) };
  });
  return { error: "", payload: { file, graph: { nodes: graphNodes, edges: graphEdges } }, orderedNodeIds };
};

export const compileGraphToChain = (nodes, edges, file, options) => {
  const compiled = compileGraphToDag(nodes, edges, file, options);
  if (compiled.error) return compiled;

  const seenSources = new Set();
  for (const { source } of edges || []) {
    if (seenSources.has(source)) return invalidGraph("线性链路中每个节点最多一条输出连线。");
    seenSources.add(source);
  }
  const steps = compiled.payload.graph.nodes.map(({ category, params }) => ({ category, params }));
  if (steps.length > WORKFLOW_MAX_STEPS) {
    return invalidGraph(`一条线性工作流最多包含 ${WORKFLOW_MAX_STEPS} 个处理节点。`);
  }
  return { ...compiled, payload: { file, steps } };
};

export const serializeWorkflowGraph = (nodes, edges) => ({
  version: 1,
  nodes: (nodes || []).map((n) => ({
    id: n.id,
    kind: n.data?.kind,
    position: { x: Math.round(n.position?.x || 0), y: Math.round(n.position?.y || 0) },
    params:
      n.data?.kind === "enhance" || n.data?.kind === "convert" || n.data?.kind === "transcribe"
        ? buildNodeStepParams(n)
        : undefined,
  })),
  edges: (edges || []).map((e) => ({
    id: e.id,
    source: e.source,
    target: e.target,
  })),
});
