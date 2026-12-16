import { buildConvertTaskFormData } from "./submitPayloadBuilders/convertPayloadBuilder.js";
import { buildEnhanceTaskFormData } from "./submitPayloadBuilders/enhancePayloadBuilder.js";
import { buildTranscriptionTaskFormData } from "./submitPayloadBuilders/transcriptionPayloadBuilder.js";

export const WORKFLOW_MAX_STEPS = 5;
export const WORKFLOW_MAX_DAG_NODES = 8;

export const NODE_KIND_META = Object.freeze({
  input: { label: "输入媒体", acceptIn: false, outputType: "media" },
  enhance: { label: "超分增强", acceptIn: true, inputType: "media", outputType: "media", sourceHandles: ["error"] },
  convert: { label: "格式转换", acceptIn: true, inputType: "media", outputType: "media", sourceHandles: ["error"] },
  transcribe: { label: "转录翻译", acceptIn: true, inputType: "media", outputType: "subtitle", sourceHandles: ["error"] },
  condition: { label: "条件判断", acceptIn: true, inputType: "media", outputType: "media", sourceHandles: ["true", "false"] },
  gate: { label: "人工确认", acceptIn: true, inputType: "media", outputType: "media" },
  output: { label: "输出产物", acceptIn: true, inputType: "any", outputType: null },
});

export const CONDITION_FIELDS = Object.freeze({
  height: "高度",
  width: "宽度",
  duration: "时长（秒）",
  has_audio: "含音轨",
  video_codec: "编码",
  file_size_mb: "大小（兆字节）",
  detected_language: "识别语言",
});
export const CONDITION_OPERATORS = Object.freeze({ lt: "<", lte: "<=", eq: "==", ne: "!=", gt: ">", gte: ">=" });
export const NUMERIC_CONDITION_FIELDS = new Set(["height", "width", "duration", "file_size_mb"]);

export const isWorkflowStep = (node) => Boolean(NODE_KIND_META[node.data?.kind]?.inputType === "media");
export const edgeSourceHandle = (edge) => edge.sourceHandle ?? edge.branch ?? null;
export const normalizeMaxRetries = (value) => Math.min(3, Math.max(0, Math.trunc(Number(value) || 0)));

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
  if (kind === "condition") {
    const { field, operator, value } = state;
    let threshold = value;
    if (NUMERIC_CONDITION_FIELDS.has(field)) threshold = Number(value);
    else if (field === "has_audio") threshold = value === true || value === "true" || value === 1;
    return { field, operator, value: threshold };
  }
  if (kind === "gate") return { note: state.note };

  let formData;
  if (kind === "convert") formData = buildConvertTaskFormData(state.convertForm);
  else if (kind === "transcribe") formData = buildTranscriptionTaskFormData(state.transcribeForm, []);
  else formData = buildEnhanceTaskFormData(state.enhanceForm);
  const params = formDataToParams(formData);
  const maxRetries = normalizeMaxRetries(state.maxRetries);
  if (maxRetries > 0) params.max_retries = maxRetries;
  return params;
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

  const sourceHandle = edgeSourceHandle(connection);
  if (sourceNode.data.kind === "condition" && !sourceMeta.sourceHandles.includes(sourceHandle)) {
    return "条件节点必须从 成立或不成立 端口连出。";
  }
  if (sourceHandle && !sourceMeta.sourceHandles?.includes(sourceHandle)) {
    return "起点没有该输出端口。";
  }
  const outputType = sourceHandle === "error" ? "media" : sourceMeta.outputType;
  if (targetMeta.inputType !== "any" && outputType !== targetMeta.inputType) {
    if (sourceNode.data?.kind === "transcribe") {
      return "转录产出的是字幕，只能连接到输出节点。";
    }
    return `端口类型不兼容：${sourceMeta.label} 无法连接到 ${targetMeta.label}。`;
  }

  const duplicate = (edges || []).some((e) => e.source === sourceId && e.target === targetId &&
    (edgeSourceHandle(e) || null) === (sourceHandle || null));
  if (duplicate) return "这两个节点之间已经存在连接。";

  if (hasPathBetween(edges, targetId, sourceId)) {
    return "不允许形成循环连接。";
  }

  if (!allowBranching && (edges || []).some((e) => e.source === sourceId)) {
    return "当前线性任务链模式每个节点仅支持单路输出。";
  }
  const allowsMultiInput = targetNode.data?.kind === "output" || targetNode.data?.kind === "gate";
  if ((!allowBranching || !allowsMultiInput) && (edges || []).some((e) => e.target === targetId)) {
    return "处理节点仅支持单路输入，不能汇合多路输入。";
  }
  if (targetNode.data?.kind === "gate") {
    const existingInputs = (edges || []).filter((e) => e.target === targetId);
    const sourceIsInput = sourceNode.data?.kind === "input";
    if ((sourceIsInput && existingInputs.length > 0) ||
        (!sourceIsInput && existingInputs.some((e) => nodeMap.get(e.source)?.data?.kind === "input"))) {
      return "人工确认节点不能同时连接输入媒体与其他上游节点。";
    }
  }

  return "";
};

const invalidGraph = (error) => ({ error, payload: null, orderedNodeIds: [] });

const isFileObject = (value) => Boolean(value && typeof value === "object" && typeof value.name === "string");

export const compileGraphToDag = (nodes, edges, fileOrMap, { isLite = false } = {}) => {
  nodes = nodes || [];
  const inputNodes = nodes.filter((node) => node.data?.kind === "input");
  if (!inputNodes.length) {
    return invalidGraph("工作流至少需要包含一个「输入媒体」节点。");
  }
  const inputIds = inputNodes.map((node) => node.id);
  const inputIdSet = new Set(inputIds);
  const nodeMap = new Map(nodes.map((node) => [node.id, node]));
  if (nodes.some((node) => typeof node.id !== "string" || !node.id.trim()) || nodeMap.size !== nodes.length) {
    return invalidGraph("工作流节点必须有非空且唯一的编号。");
  }

  let inputFileMap = {};
  if (isFileObject(fileOrMap)) {
    inputFileMap[inputIds[0]] = fileOrMap;
  } else if (fileOrMap && typeof fileOrMap === "object") {
    inputFileMap = fileOrMap;
  }

  const singleInput = inputNodes.length === 1;
  if (singleInput && !inputFileMap[inputIds[0]]) {
    return invalidGraph("请先在「输入媒体」节点选择输入文件。");
  }

  const processing = nodes.filter(isWorkflowStep);
  if (!processing.length) return invalidGraph("请至少添加一个处理节点。");
  if (processing.length > WORKFLOW_MAX_DAG_NODES) {
    return invalidGraph(`一条工作流最多包含 ${WORKFLOW_MAX_DAG_NODES} 个处理节点。`);
  }
  if (processing.some((node) => node.id === "input" || inputIdSet.has(node.id))) {
    return invalidGraph("处理节点不能使用输入节点的保留编号。");
  }
  if (isLite && processing.some((node) => node.data.kind === "convert")) {
    return invalidGraph("精简版仅支持超分增强与转录翻译节点。");
  }

  const accepted = [];
  const children = new Map(nodes.map((node) => [node.id, []]));
  for (const edge of edges || []) {
    const error = validateConnection(nodes, accepted, edge, { allowBranching: true });
    if (error) return invalidGraph(error);
    accepted.push(edge);
    if (!isWorkflowStep(nodeMap.get(edge.target))) continue;

    const source = nodeMap.get(edge.source);
    if (edgeSourceHandle(edge) !== "error" && source.data.kind === "convert" && (source.data.state?.convertForm?.convertMode || "transcode") !== "transcode") {
      return invalidGraph("该转换模式会产出多个文件，只能作为分支末步。");
    }
    children.get(edge.source).push(edge);
  }

  if (!singleInput) {
    const activeInputIds = inputIds.filter((id) => (children.get(id) || []).length > 0);
    if (!activeInputIds.length) {
      return invalidGraph("请至少将一个「输入媒体」节点连接到处理节点。");
    }
    if (activeInputIds.some((id) => !inputFileMap[id])) {
      return invalidGraph("请为每个已连接的「输入媒体」节点选择输入文件。");
    }
  }

  for (const node of processing) {
    if (node.data.kind !== "condition") continue;
    const { field, operator, value } = node.data.state || {};
    if (!Object.hasOwn(CONDITION_FIELDS, field) || !Object.hasOwn(CONDITION_OPERATORS, operator)) {
      return invalidGraph("请选择条件节点的判断字段和运算符。");
    }
    if (value == null || String(value).trim() === "" ||
        (NUMERIC_CONDITION_FIELDS.has(field) && !Number.isFinite(Number(value)))) {
      return invalidGraph("请输入有效的条件阈值。");
    }
    if (!children.get(node.id).length) {
      return invalidGraph("条件节点至少需要一条通往下游步骤的 成立或不成立 连线。");
    }
  }

  // 人工确认节点允许多路汇合输入，使用拓扑排序确定执行顺序并检查可达性。
  const indegree = new Map(processing.map((node) => [node.id, 0]));
  for (const sourceEdges of children.values()) {
    for (const edge of sourceEdges) {
      indegree.set(edge.target, (indegree.get(edge.target) || 0) + 1);
    }
  }
  const ordered = [...inputIds];
  const graphEdges = [];
  for (let i = 0; i < ordered.length; i += 1) {
    const source = ordered[i];
    for (const edge of children.get(source)) {
      const branch = edgeSourceHandle(edge);
      const edgeSource = singleInput && source === inputIds[0] ? "input" : source;
      graphEdges.push({ source: edgeSource, target: edge.target, ...(branch && { branch }) });
      const nextDegree = (indegree.get(edge.target) || 0) - 1;
      indegree.set(edge.target, nextDegree);
      if (nextDegree === 0) ordered.push(edge.target);
    }
  }
  const orderedNodeIds = ordered.slice(inputIds.length);
  if (orderedNodeIds.length !== processing.length) {
    return invalidGraph("存在未连接到输入媒体的处理节点。");
  }

  const graphNodes = orderedNodeIds.map((id) => {
    const node = nodeMap.get(id);
    const params = buildNodeStepParams(node);
    const step = { id, category: node.data.kind, params };
    // 当前链路 API 从节点顶层读取重试预算。
    if (params.max_retries) step.max_retries = params.max_retries;
    return step;
  });
  if (singleInput) {
    return { error: "", payload: { file: inputFileMap[inputIds[0]], graph: { nodes: graphNodes, edges: graphEdges } }, orderedNodeIds };
  }
  const usedInputs = inputIds.filter((id) => (children.get(id) || []).length > 0);
  const files = Object.fromEntries(usedInputs.map((id) => [id, inputFileMap[id]]));
  return { error: "", payload: { files, graph: { inputs: usedInputs, nodes: graphNodes, edges: graphEdges } }, orderedNodeIds };
};

export const compileGraphToChain = (nodes, edges, fileOrMap, options) => {
  const compiled = compileGraphToDag(nodes, edges, fileOrMap, options);
  if (compiled.error) return compiled;

  const inputCount = (nodes || []).filter((n) => n.data?.kind === "input").length;
  const outputCount = (nodes || []).filter((n) => n.data?.kind === "output").length;
  if (inputCount > 1 || outputCount > 1 ||
      compiled.payload.graph.nodes.some(({ category }) => category === "condition" || category === "gate") ||
      (edges || []).some(edgeSourceHandle)) {
    return compiled;
  }

  const seenSources = new Set();
  for (const { source } of edges || []) {
    if (seenSources.has(source)) return invalidGraph("线性链路中每个节点最多一条输出连线。");
    seenSources.add(source);
  }
  const steps = compiled.payload.graph.nodes.map(({ id, ...step }) => step);
  if (steps.length > WORKFLOW_MAX_STEPS) {
    return invalidGraph(`一条线性工作流最多包含 ${WORKFLOW_MAX_STEPS} 个处理节点。`);
  }
  return { ...compiled, payload: { file: compiled.payload.file, steps } };
};

const coordinate = (value) => Number.isFinite(value) && value !== 0 ? value : 0;
export const positionOf = (point) => ({ x: coordinate(point?.x), y: coordinate(point?.y) });

export const validViewport = (view) =>
  Number.isFinite(view?.x) && Number.isFinite(view?.y) && Number.isFinite(view?.zoom) && view.zoom > 0;

export const fileMeta = (file) => file ? {
  name: String(file.name ?? ""),
  type: String(file.type ?? ""),
  size: Number.isFinite(file.size) ? file.size : 0,
} : null;

export const serializeWorkflowGraph = (nodes, edges, viewport, inputMetaOrMap) => {
  const inputNodes = (nodes || []).filter((n) => n.data?.kind === "input");
  const inputMetas = {};
  let primaryMeta = null;
  if (inputMetaOrMap && typeof inputMetaOrMap === "object" && !("name" in inputMetaOrMap)) {
    for (const n of inputNodes) {
      const m = fileMeta(inputMetaOrMap[n.id]);
      if (m) inputMetas[n.id] = m;
    }
    primaryMeta = inputNodes.map((n) => inputMetas[n.id]).find(Boolean) || null;
  } else {
    primaryMeta = fileMeta(inputMetaOrMap);
    if (primaryMeta && inputNodes[0]) inputMetas[inputNodes[0].id] = primaryMeta;
  }
  return {
    version: 1,
    viewport: validViewport(viewport) ? { ...positionOf(viewport), zoom: viewport.zoom } : {},
    inputMeta: primaryMeta,
    ...(Object.keys(inputMetas).length ? { inputMetas } : {}),
    nodes: (nodes || []).map((n) => ({
      id: n.id,
      kind: n.data?.kind,
      position: positionOf(n.position),
      params: n.data?.kind === "condition"
        ? { ...n.data.state }
        : isWorkflowStep(n) ? buildNodeStepParams(n) : undefined,
    })),
    edges: (edges || []).map((e) => ({
      id: e.id,
      source: e.source,
      target: e.target,
      sourceHandle: edgeSourceHandle(e),
      ...(edgeSourceHandle(e) && { branch: edgeSourceHandle(e) }),
    })),
  };
};
