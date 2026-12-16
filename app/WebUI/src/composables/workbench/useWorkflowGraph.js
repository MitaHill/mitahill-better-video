import { computed, ref, watch } from "vue";
import { TRANSCRIPTION_LITE } from "../../constants/edition.js";
import { useWorkbenchFormsState } from "./useWorkbenchFormsState.js";
import {
  NODE_KIND_META,
  WORKFLOW_MAX_DAG_NODES,
  compileGraphToDag,
  edgeSourceHandle,
  fileMeta,
  positionOf,
  validViewport,
  isWorkflowStep,
  normalizeMaxRetries,
  serializeWorkflowGraph,
  validateConnection,
} from "./workflowGraphCompiler.js";

export const WORKFLOW_TEMPLATES = Object.freeze([
  { id: "enhance_transcribe", label: "超分 → 转录翻译" },
  { id: "resolution_condition", label: "条件分流：低清超分 / 高清直转" },
  { id: "gate_review", label: "人工确认：超分后确认再转录" },
  { id: "parallel_branch", label: "并行分支：超分 + 原片转录" },
  { id: "enhance_only", label: "单步视频超分" },
  { id: "transcribe_only", label: "单步转录翻译" },
]);

let nodeCounter = 0;
let edgeCounter = 0;

const nextNodeId = (prefix) => {
  nodeCounter += 1;
  return `${prefix}_${nodeCounter}`;
};

const nextEdgeId = (source, target) => {
  edgeCounter += 1;
  return `edge_${source}_${target}_${edgeCounter}`;
};

const detectMediaKind = (file) => {
  const type = String(file?.type || "").toLowerCase();
  const name = String(file?.name || "").toLowerCase();
  if (type.startsWith("image/") || /\.(png|jpe?g|webp|bmp|gif)$/.test(name)) return "image";
  if (type.startsWith("audio/") || /\.(mp3|wav|flac|m4a|ogg|aac)$/.test(name)) return "audio";
  return "video";
};

export const applySerializedParams = (kind, state, params) => {
  if (!state || !params || typeof params !== "object") return;
  if (kind === "condition") {
    state.field = params.field ?? state.field;
    state.operator = params.operator ?? state.operator;
    state.value = params.value ?? state.value;
    return;
  }
  if (kind === "gate") {
    state.note = String(params.note ?? "");
    return;
  }
  state.maxRetries = normalizeMaxRetries(params.max_retries);
  if (kind === "enhance") {
    const f = state.enhanceForm;
    if (params.input_type) f.inputType = params.input_type;
    if (params.model_name) f.modelName = params.model_name;
    if (params.upscale !== undefined) f.upscale = Number(params.upscale);
    if (params.tile !== undefined) f.tile = Number(params.tile);
    if (params.denoise_strength !== undefined) f.denoise = Number(params.denoise_strength);
    if (params.output_codec != null) f.outputCodec = params.output_codec;
    if (params.crf !== undefined) f.crf = Number(params.crf);
    if (params.keep_audio !== undefined) f.keepAudio = String(params.keep_audio) !== "false";
    if (params.fp16 !== undefined) f.fp16 = String(params.fp16) !== "false";
  } else if (kind === "transcribe") {
    const f = state.transcribeForm;
    if (params.transcription_backend) f.transcriptionBackend = params.transcription_backend;
    if (params.transcribe_mode) f.transcribeMode = params.transcribe_mode;
    if (params.subtitle_format) f.subtitleFormat = params.subtitle_format;
    if (params.whisper_model != null) f.whisperModel = params.whisper_model;
    if (params.language) f.language = params.language;
    if (params.translate_to !== undefined) f.translateTo = String(params.translate_to || "");
    if (params.temperature !== undefined) f.temperature = Number(params.temperature);
    if (params.beam_size !== undefined) f.beamSize = Number(params.beam_size);
    if (params.best_of !== undefined) f.bestOf = Number(params.best_of);
    if (params.max_line_chars !== undefined) f.maxLineChars = Number(params.max_line_chars);
  } else if (kind === "convert") {
    const f = state.convertForm;
    // 只恢复表单已有的标量字段，禁止把文件列表等写回表单。
    for (const key of Object.keys(f)) {
      const value = params[key.replace(/[A-Z]/g, (letter) => "_" + letter.toLowerCase())];
      if (value == null) continue;
      if (typeof f[key] === "number" && Number.isFinite(Number(value))) f[key] = Number(value);
      else if (typeof f[key] === "boolean") f[key] = String(value) === "true";
      else if (typeof f[key] === "string") f[key] = String(value);
    }
    if (params.watermark_timeline) {
      const timeline = JSON.parse(params.watermark_timeline);
      f.watermarkTimeline = timeline.map((segment) => Object.fromEntries(
        Object.entries(segment).map(([key, value]) => [key.replace(/_([a-z])/g, (_, c) => c.toUpperCase()), value])
      ));
    }
  }
};

export const useWorkflowGraph = ({ transcriptionRuntimeConfig, enhanceForm }) => {
  const nodes = ref([]);
  const edges = ref([]);
  const selectedNodeId = ref("");
  const selectedEdgeId = ref("");
  const inputFiles = ref({});
  const inputMetas = ref({});
  const inputPreviews = ref({});
  const viewport = ref(null);
  const firstInputId = computed(() => nodes.value.find((n) => n.data?.kind === "input")?.id || "node_input");
  const inputFile = computed(() => Object.values(inputFiles.value).find(Boolean) || null);
  const inputMeta = computed(() => inputMetas.value[firstInputId.value] || Object.values(inputMetas.value).find(Boolean) || null);
  const inputPreviewUrl = computed(() => inputPreviews.value[firstInputId.value]?.url || "");
  const inputPreviewKind = computed(() => inputPreviews.value[firstInputId.value]?.kind || "video");
  const graphNotice = ref("");
  const activeTemplate = ref("enhance_transcribe");

  const syncTranscribeNodeModel = (node) => {
    if (node?.data?.kind !== "transcribe" || !node.data.state) return;
    const config = transcriptionRuntimeConfig?.value?.transcription;
    const installed = Array.isArray(config?.installed_models)
      ? config.installed_models.map((item) => String(item || "").trim().toLowerCase()).filter(Boolean)
      : [];
    if (!installed.length || node.data.restored) return;
    const current = String(node.data.state.transcribeForm.whisperModel || "").trim().toLowerCase();
    if (installed.includes(current)) return;
    const active = String(config?.active_model || "").trim().toLowerCase();
    node.data.state.transcribeForm.whisperModel = installed.includes(active) ? active : installed[0];
  };

  const syncEnhanceNodeOptions = (node) => {
    if (node?.data?.kind !== "enhance" || !node.data.state) return;
    const codecs = enhanceForm?.outputCodecOptions;
    if (!Array.isArray(codecs) || !codecs.length) return;
    node.data.state.enhanceForm.outputCodecOptions = [...codecs];
    if (!node.data.restored && !codecs.includes(node.data.state.enhanceForm.outputCodec)) {
      node.data.state.enhanceForm.outputCodec = codecs[0];
    }
  };

  watch(
    () => transcriptionRuntimeConfig?.value,
    () => {
      nodes.value.forEach(syncTranscribeNodeModel);
    },
    { deep: true }
  );

  watch(
    () => enhanceForm?.outputCodecOptions,
    () => {
      nodes.value.forEach(syncEnhanceNodeOptions);
    },
    { deep: true }
  );

  const createWorkflowNode = (kind, position, explicitId = "") => {
    let id = explicitId;
    if (!id) {
      do {
        id = nextNodeId(kind);
      } while (nodes.value.some((node) => node.id === id));
    }
    const hasForm = kind === "enhance" || kind === "convert" || kind === "transcribe";
    const state = hasForm ? { ...useWorkbenchFormsState(), maxRetries: 0 } : null;
    const node = {
      id,
      type: "workflowNode",
      position: { x: position.x, y: position.y },
      data: {
        kind,
        state: kind === "condition"
          ? { field: "height", operator: "lt", value: 1080 }
          : kind === "gate" ? { note: "" } : state,
      },
    };
    if (kind === "transcribe") {
      syncTranscribeNodeModel(node);
    } else if (kind === "enhance") {
      syncEnhanceNodeOptions(node);
    }
    return node;
  };

  const makeEdge = (source, target, sourceHandle = null, explicitId = "") => {
    let id = explicitId;
    if (!id) {
      do {
        id = nextEdgeId(source, target);
      } while (edges.value.some((edge) => edge.id === id));
    }
    return {
      id,
      source,
      target,
      sourceHandle,
      ...(sourceHandle && { branch: sourceHandle, class: `wf-edge--${sourceHandle}` }),
      animated: !sourceHandle,
      type: "default",
    };
  };

  const applyTemplate = (templateId = "enhance_transcribe") => {
    activeTemplate.value = templateId;
    graphNotice.value = "";
    selectedEdgeId.value = "";

    const inputNode = createWorkflowNode("input", { x: 40, y: 120 }, "node_input");
    if (templateId === "enhance_only") {
      const enhanceNode = createWorkflowNode("enhance", { x: 350, y: 120 });
      const outputNode = createWorkflowNode("output", { x: 680, y: 120 }, "node_output");
      nodes.value = [inputNode, enhanceNode, outputNode];
      edges.value = [makeEdge(inputNode.id, enhanceNode.id), makeEdge(enhanceNode.id, outputNode.id)];
      selectedNodeId.value = enhanceNode.id;
      return;
    }

    if (templateId === "transcribe_only") {
      const transcribeNode = createWorkflowNode("transcribe", { x: 350, y: 120 });
      const outputNode = createWorkflowNode("output", { x: 680, y: 120 }, "node_output");
      nodes.value = [inputNode, transcribeNode, outputNode];
      edges.value = [makeEdge(inputNode.id, transcribeNode.id), makeEdge(transcribeNode.id, outputNode.id)];
      selectedNodeId.value = transcribeNode.id;
      return;
    }

    if (templateId === "parallel_branch") {
      const enhanceNode = createWorkflowNode("enhance", { x: 350, y: 20 });
      const transcribeNode = createWorkflowNode("transcribe", { x: 350, y: 360 });
      const outputNode = createWorkflowNode("output", { x: 710, y: 190 }, "node_output");
      nodes.value = [inputNode, enhanceNode, transcribeNode, outputNode];
      edges.value = [
        makeEdge(inputNode.id, enhanceNode.id),
        makeEdge(inputNode.id, transcribeNode.id),
        makeEdge(enhanceNode.id, outputNode.id),
        makeEdge(transcribeNode.id, outputNode.id),
      ];
      selectedNodeId.value = enhanceNode.id;
      return;
    }

    if (templateId === "resolution_condition") {
      const condition = createWorkflowNode("condition", { x: 370, y: 120 });
      const enhance = createWorkflowNode("enhance", { x: 710, y: 20 });
      const enhancedTranscribe = createWorkflowNode("transcribe", { x: 1050, y: 20 });
      const originalTranscribe = createWorkflowNode("transcribe", { x: 1050, y: 430 });
      const output = createWorkflowNode("output", { x: 1390, y: 220 }, "node_output");
      nodes.value = [inputNode, condition, enhance, enhancedTranscribe, originalTranscribe, output];
      edges.value = [
        makeEdge(inputNode.id, condition.id),
        makeEdge(condition.id, enhance.id, "true"),
        makeEdge(condition.id, originalTranscribe.id, "false"),
        makeEdge(enhance.id, enhancedTranscribe.id),
        makeEdge(enhancedTranscribe.id, output.id),
        makeEdge(originalTranscribe.id, output.id),
      ];
      selectedNodeId.value = condition.id;
      return;
    }

    if (templateId === "gate_review") {
      const enhance = createWorkflowNode("enhance", { x: 370, y: 80 });
      const gate = createWorkflowNode("gate", { x: 710, y: 120 });
      const transcribe = createWorkflowNode("transcribe", { x: 1050, y: 80 });
      const output = createWorkflowNode("output", { x: 1390, y: 120 }, "node_output");
      nodes.value = [inputNode, enhance, gate, transcribe, output];
      edges.value = nodes.value.slice(1).map((node, index) => makeEdge(nodes.value[index].id, node.id));
      selectedNodeId.value = gate.id;
      return;
    }

    const enhanceNode = createWorkflowNode("enhance", { x: 340, y: 80 });
    const transcribeNode = createWorkflowNode("transcribe", { x: 680, y: 80 });
    const outputNode = createWorkflowNode("output", { x: 1020, y: 120 }, "node_output");
    nodes.value = [inputNode, enhanceNode, transcribeNode, outputNode];
    edges.value = [
      makeEdge(inputNode.id, enhanceNode.id),
      makeEdge(enhanceNode.id, transcribeNode.id),
      makeEdge(transcribeNode.id, outputNode.id),
    ];
    selectedNodeId.value = enhanceNode.id;
  };

  const addNode = (kind) => {
    graphNotice.value = "";
    const isStep = isWorkflowStep({ data: { kind } });
    if (!isStep && kind !== "input" && kind !== "output") return null;
    if (isStep) {
      const processingCount = nodes.value.filter(isWorkflowStep).length;
      if (processingCount >= WORKFLOW_MAX_DAG_NODES) {
        graphNotice.value = `最多添加 ${WORKFLOW_MAX_DAG_NODES} 个处理节点。`;
        return null;
      }
      if (TRANSCRIPTION_LITE && kind === "convert") {
        graphNotice.value = "精简版暂不支持转换节点。";
        return null;
      }
    }
    const maxX = nodes.value.reduce((acc, item) => Math.max(acc, item.position?.x || 0), 80);
    const sameKindCount = nodes.value.filter((item) => item.data?.kind === kind).length;
    const pos = kind === "input"
      ? { x: 40, y: 120 + sameKindCount * 320 }
      : kind === "output"
        ? { x: Math.max(maxX, 680), y: 120 + sameKindCount * 220 }
        : { x: Math.min(maxX, 680), y: 60 + ((nodes.value.length % 3) * 110) };
    const created = createWorkflowNode(kind, pos);
    nodes.value = [...nodes.value, created];
    selectedNodeId.value = created.id;
    selectedEdgeId.value = "";
    return created;
  };

  const canRemoveNode = (nodeId) => {
    const target = nodes.value.find((n) => n.id === nodeId);
    if (!target) return false;
    const kind = target.data?.kind;
    if (kind === "input" || kind === "output") {
      return nodes.value.filter((n) => n.data?.kind === kind).length > 1;
    }
    return true;
  };

  const removeNode = (nodeId) => {
    const target = nodes.value.find((n) => n.id === nodeId);
    if (!target) return;
    if (!canRemoveNode(nodeId)) {
      graphNotice.value = target.data?.kind === "input"
        ? "工作流至少需要保留一个「输入媒体」节点。"
        : "工作流至少需要保留一个「输出产物」节点。";
      return;
    }
    if (target.data?.kind === "input") {
      const prevUrl = inputPreviews.value[nodeId]?.url;
      if (prevUrl && typeof URL !== "undefined" && typeof URL.revokeObjectURL === "function") {
        URL.revokeObjectURL(prevUrl);
      }
      const nextFiles = { ...inputFiles.value };
      const nextMetas = { ...inputMetas.value };
      const nextPreviews = { ...inputPreviews.value };
      delete nextFiles[nodeId];
      delete nextMetas[nodeId];
      delete nextPreviews[nodeId];
      inputFiles.value = nextFiles;
      inputMetas.value = nextMetas;
      inputPreviews.value = nextPreviews;
    }
    nodes.value = nodes.value.filter((n) => n.id !== nodeId);
    edges.value = edges.value.filter((e) => e.source !== nodeId && e.target !== nodeId);
    if (selectedNodeId.value === nodeId) {
      selectedNodeId.value = nodes.value[0]?.id || "";
    }
    graphNotice.value = "";
  };

  const onConnect = (connection) => {
    const err = validateConnection(nodes.value, edges.value, connection, { allowBranching: true });
    if (err) {
      graphNotice.value = err;
      return false;
    }
    graphNotice.value = "";
    edges.value = [...edges.value, makeEdge(connection.source, connection.target, edgeSourceHandle(connection))];
    return true;
  };

  const removeEdge = (edgeId) => {
    if (!edgeId) return;
    edges.value = edges.value.filter((e) => e.id !== edgeId);
    if (selectedEdgeId.value === edgeId) {
      selectedEdgeId.value = "";
    }
    graphNotice.value = "";
  };

  const autoLayout = () => {
    const nodeMap = new Map(nodes.value.map((n) => [n.id, n]));
    const inDegree = new Map(nodes.value.map((n) => [n.id, 0]));
    const adj = new Map(nodes.value.map((n) => [n.id, []]));
    for (const e of edges.value) {
      if (!nodeMap.has(e.source) || !nodeMap.has(e.target)) continue;
      adj.get(e.source).push(e.target);
      inDegree.set(e.target, (inDegree.get(e.target) || 0) + 1);
    }

    const level = new Map();
    const queue = [];
    for (const n of nodes.value) {
      if (inDegree.get(n.id) === 0) {
        level.set(n.id, 0);
        queue.push(n.id);
      }
    }
    while (queue.length) {
      const cur = queue.shift();
      const curLevel = level.get(cur) || 0;
      for (const nxt of adj.get(cur) || []) {
        const nextLevel = Math.max(level.get(nxt) || 0, curLevel + 1);
        level.set(nxt, nextLevel);
        const remaining = inDegree.get(nxt) - 1;
        inDegree.set(nxt, remaining);
        if (remaining === 0) queue.push(nxt);
      }
    }

    if ([...inDegree.values()].some((degree) => degree > 0)) {
      graphNotice.value = "工作流存在循环连线，请先修正后再排版。";
      return;
    }

    const buckets = new Map();
    for (const n of nodes.value) {
      const col = level.has(n.id) ? level.get(n.id) : 1;
      if (!buckets.has(col)) buckets.set(col, []);
      buckets.get(col).push(n.id);
    }

    const positioned = nodes.value.map((n) => {
      const col = level.has(n.id) ? level.get(n.id) : 1;
      const list = buckets.get(col) || [n.id];
      const row = list.indexOf(n.id);
      return {
        ...n,
        position: {
          x: 40 + col * 340,
          y: 40 + row * 340,
        },
      };
    });
    nodes.value = positioned;
    graphNotice.value = "已按拓扑顺序自动排版。";
  };

  const clearAllInputFiles = () => {
    for (const preview of Object.values(inputPreviews.value)) {
      if (preview?.url && typeof URL !== "undefined" && typeof URL.revokeObjectURL === "function") {
        URL.revokeObjectURL(preview.url);
      }
    }
    inputFiles.value = {};
    inputPreviews.value = {};
  };

  const setInputFile = (file, nodeId = "") => {
    if (!file && !nodeId) {
      clearAllInputFiles();
      inputMetas.value = {};
      return;
    }
    const targetId = nodeId || firstInputId.value;
    const prevUrl = inputPreviews.value[targetId]?.url;
    if (prevUrl && typeof URL !== "undefined" && typeof URL.revokeObjectURL === "function") {
      URL.revokeObjectURL(prevUrl);
    }
    const nextFiles = { ...inputFiles.value };
    const nextMetas = { ...inputMetas.value };
    const nextPreviews = { ...inputPreviews.value };
    if (!file) {
      delete nextFiles[targetId];
      delete nextMetas[targetId];
      delete nextPreviews[targetId];
    } else {
      nextFiles[targetId] = file;
      nextMetas[targetId] = fileMeta(file);
      const kind = detectMediaKind(file);
      const url = (typeof URL !== "undefined" && typeof URL.createObjectURL === "function" &&
        (typeof Blob === "undefined" || file instanceof Blob))
        ? URL.createObjectURL(file)
        : "";
      nextPreviews[targetId] = { url, kind };
    }
    inputFiles.value = nextFiles;
    inputMetas.value = nextMetas;
    inputPreviews.value = nextPreviews;
    if (file) graphNotice.value = "";
  };

  const onChainFileChange = (event, nodeId = "") => {
    const files = Array.from(event?.target?.files || []);
    setInputFile(files[0] || null, nodeId);
  };

  const selectedNode = computed(
    () => nodes.value.find((n) => n.id === selectedNodeId.value) || null
  );

  const selectedEdge = computed(
    () => edges.value.find((e) => e.id === selectedEdgeId.value) || null
  );

  const snapshot = () => serializeWorkflowGraph(nodes.value, edges.value, viewport.value, inputMetas.value);
  const exportJson = () => JSON.stringify(snapshot(), null, 2);

  const importJson = (rawText) => {
    let parsed;
    try {
      parsed = JSON.parse(String(rawText || ""));
    } catch {
      graphNotice.value = "导入失败：工作流文件格式无效。";
      return false;
    }
    if (!Array.isArray(parsed?.nodes) || !Array.isArray(parsed?.edges)) {
      graphNotice.value = "导入失败：缺少节点或连线。";
      return false;
    }
    return restoreGraph(parsed);
  };

  const restoreGraph = (parsed, layout, meta) => {
    const restoredNodes = [];
    for (const item of parsed.nodes) {
      if (!item?.id || !Object.hasOwn(NODE_KIND_META, item.kind) || (TRANSCRIPTION_LITE && item.kind === "convert")) {
        graphNotice.value = `导入失败：包含不支持的节点类型。`;
        return false;
      }
      const node = createWorkflowNode(
        item.kind,
        positionOf(layout?.positions?.[item.id] ?? item.position ?? { x: 40, y: 120 }),
        String(item.id)
      );
      node.data.restored = true;
      try {
        applySerializedParams(item.kind, node.data.state, item.params);
      } catch {
        graphNotice.value = "工作流节点参数无效。";
        return false;
      }
      if (item.max_retries != null && node.data.state) node.data.state.maxRetries = normalizeMaxRetries(item.max_retries);
      restoredNodes.push(node);
    }
    const idSet = new Set(restoredNodes.map((n) => n.id));
    if (idSet.size !== restoredNodes.length) {
      graphNotice.value = "工作流包含重复的节点编号。";
      return false;
    }
    const restoredEdges = parsed.edges
      .filter((e) => e?.source && e?.target && idSet.has(String(e.source)) && idSet.has(String(e.target)))
      .map((e) => makeEdge(String(e.source), String(e.target), edgeSourceHandle(e), e.id ? String(e.id) : ""));

    clearAllInputFiles();
    const rawMetas = parsed.inputMetas ?? parsed.input_metas;
    const restoredMetas = {};
    if (rawMetas && typeof rawMetas === "object") {
      for (const node of restoredNodes) {
        if (node.data?.kind === "input" && rawMetas[node.id]) {
          restoredMetas[node.id] = fileMeta(rawMetas[node.id]);
        }
      }
    } else {
      const singleMeta = fileMeta(meta ?? parsed.inputMeta ?? parsed.input_meta);
      const firstInput = restoredNodes.find((n) => n.data?.kind === "input");
      if (singleMeta && firstInput) restoredMetas[firstInput.id] = singleMeta;
    }
    inputMetas.value = restoredMetas;
    const view = validViewport(layout?.viewport) ? layout.viewport : parsed.viewport;
    viewport.value = validViewport(view) ? { ...view } : null;
    activeTemplate.value = "";
    nodes.value = restoredNodes;
    edges.value = restoredEdges;
    selectedNodeId.value = restoredNodes[0]?.id || "";
    selectedEdgeId.value = "";
    if (parsed.nodes.length && parsed.nodes.every((n) => !n.position && !layout?.positions?.[n.id])) autoLayout();
    graphNotice.value = "工作流已导入，运行前请重新选择输入文件。";
    return true;
  };

  const validateChain = () => {
    const compiled = compileGraphToDag(nodes.value, edges.value, inputFiles.value, {
      isLite: TRANSCRIPTION_LITE,
    });
    return compiled.error;
  };

  const buildChainPayload = () => {
    const compiled = compileGraphToDag(nodes.value, edges.value, inputFiles.value, {
      isLite: TRANSCRIPTION_LITE,
    });
    if (compiled.error || !compiled.payload) {
      throw new Error(compiled.error || "工作流配置不完整。");
    }
    const canvas = snapshot();
    return {
      ...compiled.payload,
      canvas_snapshot: {
        ...canvas,
        input_meta: canvas.inputMeta,
        ...(canvas.inputMetas ? { input_metas: canvas.inputMetas } : {}),
      },
    };
  };


  return {
    nodes,
    edges,
    selectedNodeId,
    selectedEdgeId,
    selectedNode,
    selectedEdge,
    inputFile,
    inputMeta,
    inputFiles,
    inputMetas,
    inputPreviews,
    viewport,
    snapshot,
    restoreGraph,
    inputPreviewUrl,
    inputPreviewKind,
    graphNotice,
    activeTemplate,
    applyTemplate,
    addNode,
    canRemoveNode,
    removeNode,
    onConnect,
    removeEdge,
    autoLayout,
    setInputFile,
    onChainFileChange,
    exportJson,
    importJson,
    validateChain,
    buildChainPayload,
    // 兼容旧接口字段
    chainFiles: computed(() => Object.values(inputFiles.value).filter(Boolean)),
    chainSteps: computed(() =>
      nodes.value.filter((n) => ["enhance", "convert", "transcribe"].includes(n.data?.kind))
    ),
    addStep: (category = "enhance") => addNode(category),
  };
};
