import assert from "node:assert/strict";
import test from "node:test";
import { resolveStageLabel } from "../src/composables/workbench/statusViewBuilders.js";
import { useWorkbenchStatus } from "../src/composables/workbench/useWorkbenchStatus.js";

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
