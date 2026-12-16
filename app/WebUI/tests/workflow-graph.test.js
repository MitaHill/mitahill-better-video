import assert from "node:assert/strict";
import test from "node:test";
import { effectScope } from "vue";
import { useWorkbenchFormsState } from "../src/composables/workbench/useWorkbenchFormsState.js";
import { useWorkflowGraph } from "../src/composables/workbench/useWorkflowGraph.js";

import {
  compileGraphToChain,
  compileGraphToDag,
  serializeWorkflowGraph,
  validateConnection,
} from "../src/composables/workbench/workflowGraphCompiler.js";

const makeState = () => ({
  enhanceForm: {
    files: [],
    inputType: "Video",
    modelName: "realesr-general-x4v3",
    upscale: 4,
    tile: 128,
    denoise: 0.5,
    outputCodec: "h264",
    crf: 18,
    keepAudio: true,
    fp16: true,
  },
  convertForm: useWorkbenchFormsState().convertForm,
  transcribeForm: {
    transcriptionBackend: "whisper",
    transcribeMode: "subtitle_zip",
    subtitleFormat: "srt",
    whisperModel: "large-v3-turbo-q5_0",
    language: "auto",
    translateTo: "zh",
    temperature: 0,
    beamSize: 5,
    bestOf: 5,
    maxLineChars: 42,
  },
});

const makeNode = (id, kind, x = 0, y = 0) => ({
  id,
  type: "workflowNode",
  position: { x, y },
  data: { kind, state: kind === "input" || kind === "output" ? null : makeState() },
});

test("validateConnection blocks self-loops, cycles, and subtitle-to-media links", () => {
  const nodes = [
    makeNode("in", "input"),
    makeNode("enh", "enhance"),
    makeNode("tr", "transcribe"),
    makeNode("out", "output"),
  ];
  assert.match(validateConnection(nodes, [], { source: "enh", target: "enh" }), /自身/);
  assert.match(validateConnection(nodes, [], { source: "tr", target: "enh" }), /字幕/);
  assert.match(validateConnection(nodes, [], { source: "out", target: "enh" }), /没有输出端口/);
  assert.match(validateConnection(nodes, [], { source: "enh", target: "in" }), /不能作为连线目标/);

  const edges = [
    { id: "e1", source: "in", target: "enh" },
    { id: "e2", source: "enh", target: "tr" },
  ];
  assert.match(validateConnection(nodes, edges, { source: "tr", target: "in" }), /不能作为连线目标/);
  assert.match(validateConnection(nodes, edges, { source: "enh", target: "out" }), /单路输出/);
  assert.equal(validateConnection(nodes, edges, { source: "tr", target: "out" }), "");
});

test("compileGraphToChain compiles enhance -> transcribe -> output into chain steps", () => {
  const nodes = [
    makeNode("in", "input", 40, 120),
    makeNode("enh", "enhance", 320, 120),
    makeNode("tr", "transcribe", 620, 120),
    makeNode("out", "output", 920, 120),
  ];
  const edges = [
    { id: "e1", source: "in", target: "enh" },
    { id: "e2", source: "enh", target: "tr" },
    { id: "e3", source: "tr", target: "out" },
  ];
  const fakeFile = { name: "demo.mp4" };

  const missingFile = compileGraphToChain(nodes, edges, null, { isLite: true });
  assert.match(missingFile.error, /输入文件/);

  const compiled = compileGraphToChain(nodes, edges, fakeFile, { isLite: true });
  assert.equal(compiled.error, "");
  assert.deepEqual(compiled.orderedNodeIds, ["enh", "tr"]);
  assert.equal(compiled.payload.steps.length, 2);
  assert.equal(compiled.payload.steps[0].category, "enhance");
  assert.equal(compiled.payload.steps[0].params.model_name, "realesr-general-x4v3");
  assert.equal(compiled.payload.steps[1].category, "transcribe");
  assert.equal(compiled.payload.steps[1].params.translate_to, "zh");

  const exported = serializeWorkflowGraph(nodes, edges);
  assert.equal(exported.version, 1);
  assert.equal(exported.nodes.length, 4);
  assert.equal(exported.edges.length, 3);
});

test("compileGraphToChain rejects branching and convert in lite mode", () => {
  const nodes = [
    makeNode("in", "input"),
    makeNode("enh", "enhance"),
    makeNode("tr", "transcribe"),
  ];
  const branchEdges = [
    { id: "e1", source: "in", target: "enh" },
    { id: "e2", source: "in", target: "tr" },
  ];
  const branched = compileGraphToChain(nodes, branchEdges, { name: "a.mp4" }, { isLite: true });
  assert.match(branched.error, /线性链路/);

  const liteConvert = compileGraphToChain(
    [makeNode("in", "input"), makeNode("cv", "convert")],
    [{ id: "e1", source: "in", target: "cv" }],
    { name: "a.mp4" },
    { isLite: true }
  );
  assert.match(liteConvert.error, /精简版/);
});

test("DAG connections accept fan-out and display aggregation, while rejecting merge and cycles", () => {
  const nodes = [
    makeNode("in", "input"), makeNode("a", "enhance"), makeNode("b", "enhance"),
    makeNode("c", "transcribe"), makeNode("out", "output"),
  ];
  const edges = [
    { source: "in", target: "a" }, { source: "a", target: "b" }, { source: "b", target: "out" },
  ];
  const options = { allowBranching: true };
  assert.equal(validateConnection(nodes, edges, { source: "a", target: "c" }, options), "");
  assert.equal(validateConnection(nodes, edges, { source: "in", target: "c" }, options), "");
  assert.equal(validateConnection(nodes, edges, { source: "c", target: "out" }, options), "");
  assert.match(validateConnection(nodes, edges, { source: "in", target: "b" }, options), /汇合/);
  assert.match(validateConnection(nodes, edges, { source: "b", target: "a" }, options), /循环/);
  assert.match(validateConnection(nodes, edges, { source: "c", target: "b" }, options), /字幕/);
});

test("compileGraphToDag emits topological node order and only executable edges", () => {
  const nodes = [
    makeNode("in", "input"), makeNode("a", "enhance"), makeNode("b", "transcribe"),
    makeNode("c", "enhance"), makeNode("d", "transcribe"), makeNode("out", "output"),
  ].reverse();
  const edges = [
    { source: "a", target: "c" }, { source: "in", target: "a" }, { source: "in", target: "b" },
    { source: "a", target: "d" }, { source: "c", target: "out" }, { source: "b", target: "out" },
    { source: "d", target: "out" },
  ];
  const file = { name: "video.mp4" };
  const compiled = compileGraphToDag(nodes, edges, file, { isLite: true });
  assert.equal(compiled.error, "");
  assert.equal(compiled.payload.file, file);
  assert.deepEqual(compiled.orderedNodeIds, ["a", "b", "c", "d"]);
  assert.deepEqual(compiled.payload.graph.nodes.map(({ id }) => id), compiled.orderedNodeIds);
  assert.equal(compiled.payload.graph.nodes[1].params.translate_to, "zh");
  assert.deepEqual(compiled.payload.graph.edges, [
    { source: "input", target: "a" }, { source: "input", target: "b" },
    { source: "a", target: "c" }, { source: "a", target: "d" },
  ]);
});

test("compileGraphToDag rejects invalid imported workflows", () => {
  const nodes = [
    makeNode("in", "input"), makeNode("a", "enhance"), makeNode("b", "enhance"),
    makeNode("t", "transcribe"),
  ];
  const file = { name: "video.mp4" };
  const root = { source: "in", target: "a" };
  for (const [edges, error] of [
    [[root], /未连接到输入媒体/],
    [[{ source: "a", target: "b" }, { source: "b", target: "a" }], /循环/],
    [[root, { source: "a", target: "b" }, { source: "in", target: "b" }], /汇合/],
    [[root, { source: "t", target: "b" }], /字幕/],
    [[root, { source: "a", target: "missing" }], /节点不存在/],
  ]) {
    const compiled = compileGraphToDag(nodes, edges, file);
    assert.match(compiled.error, error);
    assert.equal(compiled.payload, null);
  }
  const convertNodes = [makeNode("in", "input"), makeNode("c", "convert"), makeNode("a", "enhance")];
  convertNodes[1].data.state.convertForm.convertMode = "export_frames";
  const convertEdges = [{ source: "in", target: "c" }, { source: "c", target: "a" }];
  assert.match(compileGraphToDag(convertNodes, convertEdges, file, { isLite: true }).error, /精简版/);
  assert.match(compileGraphToDag(convertNodes, convertEdges, file).error, /多个文件/);
});

test("condition validates named ports and compiles typed thresholds into graph mode", () => {
  const condition = makeNode("check", "condition");
  condition.data.state = { field: "height", operator: "lt", value: "1080" };
  const nodes = [
    makeNode("in", "input"), condition, makeNode("enh", "enhance"),
    makeNode("tr", "transcribe"), makeNode("out", "output"),
  ];
  const incoming = { source: "in", target: "check" };
  const hit = { source: "check", target: "enh", sourceHandle: "true" };
  const miss = { source: "check", target: "tr", sourceHandle: "false" };
  const options = { allowBranching: true };
  assert.match(validateConnection(nodes, [incoming], { source: "check", target: "enh" }, options), /成立或不成立/);
  assert.match(validateConnection(nodes, [], { ...hit, source: "enh", target: "tr" }, options), /没有该输出端口/);
  assert.equal(validateConnection(nodes, [incoming, hit], miss, options), "");
  assert.match(validateConnection(nodes, [incoming, hit], { ...miss, target: "enh" }, options), /汇合/);

  const file = { name: "video.mp4" };
  const compiled = compileGraphToChain(nodes, [incoming, hit, miss], file);
  assert.equal(compiled.error, "");
  assert.deepEqual(compiled.payload.graph.nodes[0], {
    id: "check", category: "condition", params: { field: "height", operator: "lt", value: 1080 },
  });
  assert.deepEqual(compiled.payload.graph.edges, [
    { source: "input", target: "check" },
    { source: "check", target: "enh", branch: "true" },
    { source: "check", target: "tr", branch: "false" },
  ]);

  condition.data.state = { field: "has_audio", operator: "eq", value: "false" };
  const booleanCondition = compileGraphToDag(nodes, [incoming, hit, miss], file);
  assert.equal(booleanCondition.payload.graph.nodes[0].params.value, false);
});

test("gate compiles its optional note and preserves graph mode for a linear path", () => {
  const gate = makeNode("review", "gate");
  gate.data.state = { note: "检查增强效果" };
  const nodes = [makeNode("in", "input"), gate, makeNode("tr", "transcribe")];
  const edges = [{ source: "in", target: "review" }, { source: "review", target: "tr" }];
  const compiled = compileGraphToChain(nodes, edges, { name: "video.mp4" });
  assert.equal(compiled.error, "");
  assert.deepEqual(compiled.payload.graph.nodes[0], {
    id: "review", category: "gate", params: { note: "检查增强效果" },
  });
});

test("transcribe error output carries media, survives serialization and sends the retry budget", () => {
  const cloud = makeNode("cloud", "transcribe");
  cloud.data.state.transcribeForm.transcriptionBackend = "elevenlabs";
  cloud.data.state.maxRetries = "2";
  const nodes = [makeNode("in", "input"), cloud, makeNode("local", "transcribe"), makeNode("out", "output")];
  const incoming = { source: "in", target: "cloud" };
  const fallback = { source: "cloud", target: "local", sourceHandle: "error" };
  const success = { source: "cloud", target: "out" };
  const options = { allowBranching: true };
  assert.match(validateConnection(nodes, [incoming], { ...fallback, sourceHandle: null }, options), /字幕/);
  assert.equal(validateConnection(nodes, [incoming, success], fallback, options), "");
  assert.match(validateConnection(nodes, [fallback], { source: "local", target: "cloud", sourceHandle: "error" }, options), /循环/);
  const edges = [incoming, fallback, success];
  const compiled = compileGraphToChain(nodes, edges, { name: "video.mp4" });
  assert.equal(compiled.error, "");
  assert.deepEqual(compiled.payload.graph.edges[1], { source: "cloud", target: "local", branch: "error" });
  assert.equal(compiled.payload.graph.nodes[0].params.max_retries, 2);
  assert.equal(compiled.payload.graph.nodes[0].max_retries, 2);
  assert.equal(compiled.payload.graph.nodes[1].params.max_retries, undefined);
  const saved = serializeWorkflowGraph(nodes, edges);
  assert.equal(saved.edges[1].sourceHandle, "error");
  assert.equal(saved.edges[1].branch, "error");
  assert.equal(saved.nodes[1].params.max_retries, 2);
});

test("multi-output conversion allows a media fallback but still rejects a normal downstream step", () => {
  const convert = makeNode("frames", "convert");
  convert.data.state.convertForm.convertMode = "export_frames";
  convert.data.state.maxRetries = 3;
  const nodes = [makeNode("in", "input"), convert, makeNode("tr", "transcribe")];
  const edges = [{ source: "in", target: "frames" }, { source: "frames", target: "tr", sourceHandle: "error" }];
  const compiled = compileGraphToDag(nodes, edges, { name: "video.mp4" });
  assert.equal(compiled.error, "");
  assert.equal(compiled.payload.graph.nodes[0].params.max_retries, 3);
  assert.match(compileGraphToDag(nodes, [edges[0], { ...edges[1], sourceHandle: null }], { name: "video.mp4" }).error, /多个文件/);
});

test("workflow templates and imported JSON preserve control nodes, branch handles and retries", () => {
  const scope = effectScope();
  try {
    const workflow = scope.run(() => useWorkflowGraph({}));
    const file = { name: "video.mp4" };
    workflow.applyTemplate("resolution_condition");
    const before = compileGraphToDag(workflow.nodes.value, workflow.edges.value, file);
    assert.equal(before.error, "");
    assert.deepEqual(before.payload.graph.edges.map((edge) => edge.branch).filter(Boolean), ["true", "false"]);
    const exported = JSON.parse(workflow.exportJson());
    for (const edge of exported.edges) delete edge.sourceHandle;
    assert.equal(workflow.importJson(JSON.stringify(exported)), true);
    assert.deepEqual(workflow.edges.value.map((edge) => edge.sourceHandle).filter(Boolean), ["true", "false"]);
    assert.deepEqual(compileGraphToDag(workflow.nodes.value, workflow.edges.value, file).payload.graph, before.payload.graph);

    workflow.applyTemplate("gate_review");
    const gate = workflow.nodes.value.find((node) => node.data.kind === "gate");
    gate.data.state.note = "确认后再继续";
    const transcribe = workflow.nodes.value.find((node) => node.data.kind === "transcribe");
    transcribe.data.state.maxRetries = 3;
    const local = workflow.addNode("transcribe");
    assert.equal(workflow.onConnect({ source: transcribe.id, target: local.id, sourceHandle: "error" }), true);
    assert.equal(workflow.importJson(workflow.exportJson()), true);
    const compiled = compileGraphToDag(workflow.nodes.value, workflow.edges.value, file);
    assert.equal(compiled.error, "");
    assert.deepEqual(compiled.payload.graph.nodes.find((node) => node.id === gate.id).params, { note: "确认后再继续" });
    assert.equal(compiled.payload.graph.nodes.find((node) => node.id === transcribe.id).params.max_retries, 3);
    assert.deepEqual(compiled.payload.graph.edges.at(-1), { source: transcribe.id, target: local.id, branch: "error" });
  } finally {
    scope.stop();
  }
});

test("gate allows multiple upstream inputs and compiles a valid topological DAG", () => {
  const nodes = [
    makeNode("in", "input"),
    makeNode("enh", "enhance"),
    makeNode("tr", "transcribe"),
    makeNode("review", "gate"),
    makeNode("out", "output"),
  ];
  const edges = [
    { source: "in", target: "enh" },
    { source: "enh", target: "tr" },
    { source: "enh", target: "review", sourceHandle: "error" },
    { source: "tr", target: "review", sourceHandle: "error" },
    { source: "tr", target: "out" },
    { source: "review", target: "out" },
  ];
  assert.equal(validateConnection(nodes, edges.slice(0, 3), edges[3], { allowBranching: true }), "");
  assert.match(validateConnection(nodes, edges.slice(0, 3), { source: "in", target: "review" }, { allowBranching: true }), /不能同时连接输入媒体/);

  const compiled = compileGraphToDag(nodes, edges, { name: "video.mp4" });
  assert.equal(compiled.error, "");
  assert.deepEqual(compiled.orderedNodeIds, ["enh", "tr", "review"]);
  assert.deepEqual(
    compiled.payload.graph.edges.filter((edge) => edge.target === "review"),
    [
      { source: "enh", target: "review", branch: "error" },
      { source: "tr", target: "review", branch: "error" },
    ]
  );
});

test("supports multiple input and output nodes in compiler and graph state", () => {
  const nodes = [
    makeNode("in1", "input"),
    makeNode("in2", "input"),
    makeNode("enh", "enhance"),
    makeNode("tr", "transcribe"),
    makeNode("out1", "output"),
    makeNode("out2", "output"),
  ];
  const edges = [
    { source: "in1", target: "enh" },
    { source: "enh", target: "out1" },
    { source: "in2", target: "tr" },
    { source: "tr", target: "out2" },
  ];
  const missing = compileGraphToDag(nodes, edges, { in1: { name: "a.mp4", size: 10 } });
  assert.match(missing.error, /输入文件/);

  const files = { in1: { name: "a.mp4", size: 10 }, in2: { name: "b.mp4", size: 20 } };
  const compiled = compileGraphToChain(nodes, edges, files);
  assert.equal(compiled.error, "");
  assert.deepEqual(compiled.payload.graph.inputs, ["in1", "in2"]);
  assert.deepEqual(Object.keys(compiled.payload.files), ["in1", "in2"]);
  assert.deepEqual(
    compiled.payload.graph.edges,
    [{ source: "in1", target: "enh" }, { source: "in2", target: "tr" }]
  );

  const scope = effectScope();
  try {
    const workflow = scope.run(() => useWorkflowGraph({}));
    workflow.applyTemplate("enhance_transcribe");
    const firstIn = workflow.nodes.value.find((n) => n.data.kind === "input");
    const firstOut = workflow.nodes.value.find((n) => n.data.kind === "output");
    assert.equal(workflow.canRemoveNode(firstIn.id), false);
    assert.equal(workflow.canRemoveNode(firstOut.id), false);

    const secondIn = workflow.addNode("input");
    const secondOut = workflow.addNode("output");
    assert.equal(workflow.canRemoveNode(firstIn.id), true);
    assert.equal(workflow.canRemoveNode(secondIn.id), true);
    assert.equal(workflow.canRemoveNode(secondOut.id), true);

    workflow.setInputFile({ name: "first.mp4", size: 100 }, firstIn.id);
    workflow.setInputFile({ name: "second.mp4", size: 200 }, secondIn.id);
    const saved = JSON.parse(workflow.exportJson());
    assert.equal(saved.inputMetas[firstIn.id].name, "first.mp4");
    assert.equal(saved.inputMetas[secondIn.id].name, "second.mp4");

    workflow.removeNode(secondIn.id);
    workflow.removeNode(secondOut.id);
    assert.equal(workflow.canRemoveNode(firstIn.id), false);
    assert.equal(workflow.canRemoveNode(firstOut.id), false);
  } finally {
    scope.stop();
  }
});
