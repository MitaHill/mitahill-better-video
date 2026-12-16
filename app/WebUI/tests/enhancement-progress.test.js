import assert from "node:assert/strict";
import test from "node:test";
import { resolveStageLabel } from "../src/composables/workbench/statusViewBuilders.js";
import { useWorkbenchStatus } from "../src/composables/workbench/useWorkbenchStatus.js";
import { useWorkflowRuntime } from "../src/composables/workbench/useWorkflowRuntime.js";

test("增强任务刷新时保留编码阶段和全片帧数", async (t) => {
  const previous = globalThis.Image;
  globalThis.Image = class {};
  t.after(() => {
    if (previous === undefined) delete globalThis.Image;
    else globalThis.Image = previous;
  });
  t.mock.method(globalThis, "fetch", async () => Response.json({
    task_id: "1234", task_params: { task_category: "enhance" },
    status: "PROCESSING", stage: "encode", unit_done: 608, unit_total: 1795,
    task_progress: { total_segments: 3, total_frames: 1795 },
    segment_progress: { segment_index: 2, last_done_frame: 208, total_frames: 208 },
  }));
  const view = useWorkbenchStatus({ parseJsonSafe: (res) => res.json() });
  view.statusQuery.value = "1234";
  await view.fetchStatus();
  assert.equal(view.statusError.value, "");
  assert.equal(resolveStageLabel(view.live.stage), "编码中");
  assert.equal(resolveStageLabel("merge"), "合并分段中");
  assert.deepEqual([view.live.unitDone, view.live.unitTotal], [608, 1795]);
  assert.deepEqual([view.live.segmentFrame, view.live.segmentTotal], [208, 208]);
});

test("工作流节点在实时逐帧事件与滞后轮询并发时不回跳帧数，重试时仍允许归零", () => {
  const runtime = useWorkflowRuntime();
  const baseChild = {
    task_id: "0003",
    node_id: "enhance_4",
    task_category: "enhance",
    status: "PROCESSING",
    stage: "enhance",
    progress: 2,
    unit_done: 99,
    unit_total: 38478,
    unit_label: "帧",
    retry_count: 0,
    updated_at: "2026-12-16T13:33:00.000000+00:00",
  };
  runtime.bind({
    batch_id: "9951",
    run_id: "run-1",
    updated_at: "2026-12-16T13:33:00.000000+00:00",
    children: [baseChild],
  });
  assert.equal(runtime.nodeRuntime.value.enhance_4.unitDone, 99);

  // 实时逐帧推送推进到 125 帧并携带事件时间戳
  assert.equal(runtime.onFrame({
    batch_id: "9951",
    run_id: "run-1",
    updated_at: "2026-12-16T13:33:02.100000+00:00",
    children: [{ ...baseChild, unit_done: 125, updated_at: "2026-12-16T13:33:02.100000+00:00" }],
  }), true);
  assert.equal(runtime.nodeRuntime.value.enhance_4.unitDone, 125);

  // 早于实时事件的轮询响应（仍停留在上次落库的 99 帧）被时间戳直接丢弃
  assert.equal(runtime.onFrame({
    batch_id: "9951",
    run_id: "run-1",
    updated_at: "2026-12-16T13:33:00.000000+00:00",
    children: [baseChild],
  }), false);
  assert.equal(runtime.nodeRuntime.value.enhance_4.unitDone, 125);

  // 即使乱序收到相同或更新时间戳但帧数落后的同轮 PROCESSING 快照，也不回退已显示帧数
  assert.equal(runtime.onFrame({
    batch_id: "9951",
    run_id: "run-1",
    updated_at: "2026-12-16T13:33:02.500000+00:00",
    children: [{ ...baseChild, unit_done: 118, updated_at: "2026-12-16T13:33:02.500000+00:00" }],
  }), true);
  assert.equal(runtime.nodeRuntime.value.enhance_4.unitDone, 125);

  // 原地重试重置为 PENDING 时允许进度和帧数归零
  assert.equal(runtime.onFrame({
    batch_id: "9951",
    run_id: "run-1",
    updated_at: "2026-12-16T13:34:00.000000+00:00",
    children: [{
      ...baseChild,
      status: "PENDING",
      stage: "pending",
      progress: 0,
      unit_done: 0,
      unit_total: 0,
      updated_at: "2026-12-16T13:34:00.000000+00:00",
    }],
  }), true);
  assert.equal(runtime.nodeRuntime.value.enhance_4.unitDone, 0);
  assert.equal(runtime.nodeRuntime.value.enhance_4.progress, 0);
});
