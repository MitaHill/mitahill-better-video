import { computed, ref, watch } from "vue";
import { TRANSCRIPTION_LITE } from "../../constants/edition";
import { useWorkbenchFormsState } from "./useWorkbenchFormsState";
import {
  WORKFLOW_MAX_DAG_NODES,
  compileGraphToDag,
  serializeWorkflowGraph,
  validateConnection,
} from "./workflowGraphCompiler";

export const WORKFLOW_TEMPLATES = Object.freeze([
  { id: "enhance_transcribe", label: "超分 → 转录翻译" },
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

const applySerializedParams = (kind, state, params) => {
  if (!state || !params || typeof params !== "object") return;
  if (kind === "enhance") {
    const f = state.enhanceForm;
    if (params.input_type) f.inputType = params.input_type;
    if (params.model_name) f.modelName = params.model_name;
    if (params.upscale !== undefined) f.upscale = Number(params.upscale) || f.upscale;
    if (params.tile !== undefined) f.tile = Number(params.tile) || f.tile;
    if (params.denoise_strength !== undefined) f.denoise = Number(params.denoise_strength);
    if (params.output_codec) f.outputCodec = params.output_codec;
    if (params.crf !== undefined) f.crf = Number(params.crf);
    if (params.keep_audio !== undefined) f.keepAudio = String(params.keep_audio) !== "false";
    if (params.fp16 !== undefined) f.fp16 = String(params.fp16) !== "false";
  } else if (kind === "transcribe") {
    const f = state.transcribeForm;
    if (params.transcription_backend) f.transcriptionBackend = params.transcription_backend;
    if (params.transcribe_mode) f.transcribeMode = params.transcribe_mode;
    if (params.subtitle_format) f.subtitleFormat = params.subtitle_format;
    if (params.whisper_model) f.whisperModel = params.whisper_model;
    if (params.language) f.language = params.language;
    if (params.translate_to !== undefined) f.translateTo = String(params.translate_to || "");
    if (params.temperature !== undefined) f.temperature = Number(params.temperature) || 0;
    if (params.beam_size !== undefined) f.beamSize = Number(params.beam_size) || 5;
    if (params.best_of !== undefined) f.bestOf = Number(params.best_of) || 5;
    if (params.max_line_chars !== undefined) f.maxLineChars = Number(params.max_line_chars) || 42;
  } else if (kind === "convert") {
    const f = state.convertForm;
    if (params.convert_mode) f.convertMode = params.convert_mode;
    if (params.output_format) f.outputFormat = params.output_format;
  }
};

export const useWorkflowGraph = ({ transcriptionRuntimeConfig, enhanceForm }) => {
  const nodes = ref([]);
  const edges = ref([]);
  const selectedNodeId = ref("");
  const selectedEdgeId = ref("");
  const inputFile = ref(null);
  const inputPreviewUrl = ref("");
  const inputPreviewKind = ref("video");
  const graphNotice = ref("");
  const activeTemplate = ref("enhance_transcribe");

  const syncTranscribeNodeModel = (node) => {
    if (node?.data?.kind !== "transcribe" || !node.data.state) return;
    const config = transcriptionRuntimeConfig?.value?.transcription;
    const installed = Array.isArray(config?.installed_models)
      ? config.installed_models.map((item) => String(item || "").trim().toLowerCase()).filter(Boolean)
      : [];
    if (!installed.length) return;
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
    if (!codecs.includes(node.data.state.enhanceForm.outputCodec)) {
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
    const id = explicitId || nextNodeId(kind);
    const hasForm = kind === "enhance" || kind === "convert" || kind === "transcribe";
    const node = {
      id,
      type: "workflowNode",
      position: { x: position.x, y: position.y },
      data: {
        kind,
        state: hasForm ? useWorkbenchFormsState() : null,
      },
    };
    if (kind === "transcribe") {
      syncTranscribeNodeModel(node);
    } else if (kind === "enhance") {
      syncEnhanceNodeOptions(node);
    }
    return node;
  };

  const makeEdge = (source, target, explicitId = "") => ({
    id: explicitId || nextEdgeId(source, target),
    source,
    target,
    animated: true,
    type: "default",
  });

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
      const enhanceNode = createWorkflowNode("enhance", { x: 350, y: 50 });
      const transcribeNode = createWorkflowNode("transcribe", { x: 350, y: 280 });
      const outputNode = createWorkflowNode("output", { x: 680, y: 120 }, "node_output");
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

    const enhanceNode = createWorkflowNode("enhance", { x: 340, y: 120 });
    const transcribeNode = createWorkflowNode("transcribe", { x: 650, y: 120 });
    const outputNode = createWorkflowNode("output", { x: 960, y: 120 }, "node_output");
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
    const processingCount = nodes.value.filter((n) =>
      ["enhance", "convert", "transcribe"].includes(n.data?.kind)
    ).length;
    if (processingCount >= WORKFLOW_MAX_DAG_NODES) {
      graphNotice.value = `最多添加 ${WORKFLOW_MAX_DAG_NODES} 个处理节点。`;
      return null;
    }
    if (TRANSCRIPTION_LITE && kind === "convert") {
      graphNotice.value = "NanoPi M6 版暂不支持转换节点。";
      return null;
    }
    const maxX = nodes.value.reduce((acc, item) => Math.max(acc, item.position?.x || 0), 80);
    const offsetY = 60 + ((nodes.value.length % 3) * 110);
    const created = createWorkflowNode(kind, { x: Math.min(maxX, 680), y: offsetY });
    nodes.value = [...nodes.value, created];
    selectedNodeId.value = created.id;
    selectedEdgeId.value = "";
    return created;
  };

  const removeNode = (nodeId) => {
    const target = nodes.value.find((n) => n.id === nodeId);
    if (!target) return;
    if (target.data?.kind === "input" || target.data?.kind === "output") {
      graphNotice.value = "输入媒体和输出产物节点不可删除。";
      return;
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
    edges.value = [...edges.value, makeEdge(connection.source, connection.target)];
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
          x: 40 + col * 310,
          y: 110 + row * 210,
        },
      };
    });
    nodes.value = positioned;
    graphNotice.value = "已按拓扑顺序自动排版。";
  };

  const setInputFile = (file) => {
    if (inputPreviewUrl.value) {
      URL.revokeObjectURL(inputPreviewUrl.value);
      inputPreviewUrl.value = "";
    }
    inputFile.value = file || null;
    if (!file) return;
    inputPreviewKind.value = detectMediaKind(file);
    if (typeof URL !== "undefined" && typeof URL.createObjectURL === "function") {
      inputPreviewUrl.value = URL.createObjectURL(file);
    }
    graphNotice.value = "";
  };

  const onChainFileChange = (event) => {
    const files = Array.from(event?.target?.files || []);
    setInputFile(files[0] || null);
  };

  const selectedNode = computed(
    () => nodes.value.find((n) => n.id === selectedNodeId.value) || null
  );

  const selectedEdge = computed(
    () => edges.value.find((e) => e.id === selectedEdgeId.value) || null
  );

  const exportJson = () => JSON.stringify(serializeWorkflowGraph(nodes.value, edges.value), null, 2);

  const importJson = (rawText) => {
    let parsed;
    try {
      parsed = JSON.parse(String(rawText || ""));
    } catch {
      graphNotice.value = "导入失败：不是合法的 JSON 格式。";
      return false;
    }
    if (!Array.isArray(parsed?.nodes) || !Array.isArray(parsed?.edges)) {
      graphNotice.value = "导入失败：缺少 nodes 或 edges 字段。";
      return false;
    }
    const allowedKinds = new Set(
      TRANSCRIPTION_LITE
        ? ["input", "enhance", "transcribe", "output"]
        : ["input", "enhance", "convert", "transcribe", "output"]
    );
    const restoredNodes = [];
    for (const item of parsed.nodes) {
      if (!item?.id || !allowedKinds.has(item?.kind)) {
        graphNotice.value = `导入失败：包含不支持的节点类型 ${item?.kind || "(空)"}。`;
        return false;
      }
      const node = createWorkflowNode(
        item.kind,
        { x: Number(item.position?.x) || 40, y: Number(item.position?.y) || 120 },
        String(item.id)
      );
      applySerializedParams(item.kind, node.data.state, item.params);
      restoredNodes.push(node);
    }
    const idSet = new Set(restoredNodes.map((n) => n.id));
    const restoredEdges = parsed.edges
      .filter((e) => e?.source && e?.target && idSet.has(String(e.source)) && idSet.has(String(e.target)))
      .map((e) => makeEdge(String(e.source), String(e.target), e.id ? String(e.id) : ""));

    nodes.value = restoredNodes;
    edges.value = restoredEdges;
    selectedNodeId.value = restoredNodes[0]?.id || "";
    selectedEdgeId.value = "";
    graphNotice.value = "工作流模板已导入（请重新选择输入媒体文件）。";
    return true;
  };

  const validateChain = () => {
    const compiled = compileGraphToDag(nodes.value, edges.value, inputFile.value, {
      isLite: TRANSCRIPTION_LITE,
    });
    return compiled.error;
  };

  const buildChainPayload = () => {
    const compiled = compileGraphToDag(nodes.value, edges.value, inputFile.value, {
      isLite: TRANSCRIPTION_LITE,
    });
    if (compiled.error || !compiled.payload) {
      throw new Error(compiled.error || "工作流配置不完整。");
    }
    return compiled.payload;
  };

  // 初始化默认模板
  applyTemplate("enhance_transcribe");

  return {
    nodes,
    edges,
    selectedNodeId,
    selectedEdgeId,
    selectedNode,
    selectedEdge,
    inputFile,
    inputPreviewUrl,
    inputPreviewKind,
    graphNotice,
    activeTemplate,
    applyTemplate,
    addNode,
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
    chainFiles: computed(() => (inputFile.value ? [inputFile.value] : [])),
    chainSteps: computed(() =>
      nodes.value.filter((n) => ["enhance", "convert", "transcribe"].includes(n.data?.kind))
    ),
    addStep: (category = "enhance") => addNode(category),
  };
};
