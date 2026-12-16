import assert from "node:assert/strict";
import test from "node:test";
import { ref } from "vue";
import { useWorkflowPersistence } from "../src/composables/workbench/useWorkflowPersistence.js";
import { selectRunAction, useWorkflowRuntime } from "../src/composables/workbench/useWorkflowRuntime.js";

const retryActions = {
  retry_failed: { available: true },
  rerun: { available: true },
};

test("run action follows server availability", () => {
  assert.equal(selectRunAction(retryActions), "retry_failed");
  assert.equal(selectRunAction({ ...retryActions, retry_failed: { available: false } }), "rerun");
  assert.equal(selectRunAction({ rerun: { available: false, reason_code: "missing_input" } }), "select_file");
  assert.equal(selectRunAction({ rerun: { available: false, reason_code: "active" } }), "run");
});

test("retry stays on the bound canvas and ignores a stale pre-retry frame", async (t) => {
  const oldDate = "2026-12-16T10:00:00Z";
  const newDate = "2026-12-16T10:00:01Z";
  const graph = {
    inputFile: ref(null),
    graphNotice: ref(""),
    snapshot: () => snapshot.value,
    restoreGraph: () => true,
  };
  const snapshot = ref({ nodes: [{ id: "a", position: { x: 1, y: 1 }, params: {} }], edges: [], viewport: {}, inputMeta: {} });
  const failed = {
    batch_id: "9950", run_id: "run", updated_at: oldDate,
    submitted_graph: snapshot.value, layout_revision: 1, run_actions: retryActions,
    children: [{ task_id: "0001", node_id: "a", status: "FAILED", progress: 50, updated_at: oldDate }],
  };
  const pending = {
    ...failed, updated_at: newDate, run_actions: {},
    children: [{ ...failed.children[0], status: "PENDING", progress: 0, updated_at: newDate }],
  };
  const calls = [];
  const opened = [];
  let finishPost;
  t.mock.method(globalThis, "fetch", async (url, options) => {
    calls.push([url, options]);
    if (options?.method === "POST") return new Promise((resolve) => { finishPost = resolve; });
    return Response.json(failed);
  });
  const runtime = useWorkflowRuntime();
  const persistence = useWorkflowPersistence({ graph, runtime, openChain: (id) => opened.push(id) });
  await persistence.load("9950");
  assert.equal(persistence.runAction.value, "retry_failed");
  snapshot.value.nodes[0].position.x = 45;
  snapshot.value.viewport.zoom = 2;
  assert.equal(persistence.runAction.value, "retry_failed");

  snapshot.value.nodes[0].params.crf = 23;
  assert.equal(persistence.runAction.value, "run");
  delete snapshot.value.nodes[0].params.crf;
  graph.inputFile.value = {};
  assert.equal(persistence.runAction.value, "run");
  graph.inputFile.value = null;

  const first = persistence.retryRun("retry_failed");
  await persistence.retryRun("rerun");
  assert.equal(persistence.retrying.value, true);
  assert.equal(calls.length, 2);
  assert.equal(calls[1][0], "/api/chains/9950/retry");
  assert.deepEqual(JSON.parse(calls[1][1].body), { mode: "retry_failed", run_id: "run" });
  finishPost(Response.json(pending));
  await first;
  assert.equal(persistence.retrying.value, false);
  assert.equal(runtime.activeChainId.value, "9950");
  assert.equal(runtime.isActive.value, true);
  assert.equal(runtime.nodeRuntime.value.a.status, "PENDING");
  assert.equal(runtime.nodeRuntime.value.a.progress, 0);
  assert.equal(runtime.onFrame(failed), false);
  assert.deepEqual(opened, []);
  assert.equal(snapshot.value.nodes[0].position.x, 45);
  assert.equal(snapshot.value.viewport.zoom, 2);
});
