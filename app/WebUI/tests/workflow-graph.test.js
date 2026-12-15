import assert from "node:assert/strict";
import test from "node:test";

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
  convertForm: {
    files: [],
    convertMode: "transcode",
    outputFormat: "mp4",
  },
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
  assert.match(liteConvert.error, /NanoPi M6/);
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
  assert.match(compileGraphToDag(convertNodes, convertEdges, file, { isLite: true }).error, /NanoPi M6/);
  assert.match(compileGraphToDag(convertNodes, convertEdges, file).error, /多个文件/);
});
