import assert from "node:assert/strict";
import { test } from "node:test";
import { load } from "./helpers/load.mjs";
const { actions } = await load({ actions: "./src/app/taskActions" });
const { labActions, displayStatus } = actions;
const train = {
  id: "task-A",
  status: "interrupted",
  request: { name: "同名", formula_action: "conditioned_alpha_training" },
  training_summary: { checkpoint: true, candidate_count: 12 },
};
test("saved pause, exceptional interruption and same-name tasks stay separate", () => {
  const pause = { ...train, result: { alpha_lab_model: "task-A" } };
  assert.equal(displayStatus(pause), "paused");
  assert.deepEqual(
    labActions(pause).map((a) => a.to),
    [
      "/factor-research/training/task-A",
      "/factor-research/training/new?parent=task-A",
    ],
  );
  assert.equal(displayStatus(train), "interrupted");
  assert.deepEqual(
    labActions(train).map((a) => a.label),
    ["查看训练", "复用配置"],
  );
  const other = {
    ...train,
    id: "task-B",
    status: "succeeded",
    result: { alpha_lab_model: "task-B" },
  };
  assert.deepEqual(
    labActions(other).map((a) => a.to),
    [
      "/factor-research/training/task-B",
      "/factor-research/candidates/task-B",
      "/factor-research/training/new?parent=task-B",
    ],
  );
});
test("single and batch links pin the validation id even with repeated formulas", () => {
  const job = {
    id: "first",
    status: "succeeded",
    request: {
      formula_action: "conditioned_alpha_validation",
      model_id: "model",
      candidate_ids: ["one"],
    },
  };
  const path = "/factor-research/candidates/model?";
  assert.equal(labActions(job)[0].to, path + "candidate=one&validation=first");
  assert.equal(
    labActions({ ...job, id: "again" })[0].to,
    path + "candidate=one&validation=again",
  );
  assert.equal(
    labActions({
      ...job,
      request: { ...job.request, candidate_ids: ["one", "two"] },
    })[0].to,
    path + "validation=first",
  );
  assert.equal(
    displayStatus({
      ...job,
      result: { validation_failures: { two: "missing" } },
    }),
    "partial",
  );
});
test("portfolio uses the owner before publication and rejects mismatched receipts", () => {
  const p = {
    id: "run",
    status: "running",
    request: {
      formula_action: "conditioned_alpha_portfolio",
      model_id: "owner",
    },
  };
  assert.equal(
    labActions(p)[0].to,
    "/factor-research/portfolios/owner?run=run",
  );
  assert.deepEqual(
    labActions({ ...p, result: { alpha_lab_model: "other" } }),
    [],
  );
});

test("archive re-selection never follows another job or offers resume", () => {
  const replay = {
    ...train,
    id: "task-replay",
    status: "running",
    request: {
      formula_action: "conditioned_alpha_reselect",
      model_id: "task-parent",
    },
  };
  assert.deepEqual(
    labActions(replay).map((action) => action.to),
    [
      "/factor-research/training/task-replay",
      "/factor-research/candidates/task-parent",
    ],
  );
  assert.deepEqual(
    labActions({
      ...replay,
      status: "succeeded",
      result: { alpha_lab_model: replay.id },
    }).map((action) => action.to),
    [
      "/factor-research/training/task-replay",
      "/factor-research/candidates/task-replay",
      "/factor-research/candidates/task-parent",
    ],
  );
});
