import type { ResearchTask } from "../api/research";
import type { LabTask } from "../api/alphaLab";
import { paths } from "./routes";

export const shortId = (id: string) =>
  /^(task|formula)-/.test(id)
    ? id.replace(/^(task|formula)-/, "").slice(0, 8)
    : id;
type Task = ResearchTask | LabTask;
type Action = { label: string; to: string };
export function taskKind(task: Task) {
  return "formula_action" in task.request
    ? task.request.formula_action
    : undefined;
}
export function isPaused(task: Task) {
  return (
    taskKind(task) === "conditioned_alpha_training" &&
    task.status === "interrupted" &&
    task.result?.alpha_lab_model === task.id
  );
}
export function displayStatus(task: Task) {
  if (isPaused(task)) return "paused";
  if (
    task.status === "succeeded" &&
    taskKind(task) === "conditioned_alpha_validation" &&
    Object.keys(task.result?.validation_failures ?? {}).length
  )
    return "partial";
  return task.status;
}

export function trainingLinks(
  id: string,
  checkpoint: boolean,
  candidates: boolean,
): Action[] {
  const links = [{ label: "查看训练", to: paths.alphaLabTraining(id) }];
  if (candidates)
    links.push({ label: "查看候选", to: paths.alphaCandidates(id) });
  if (checkpoint)
    links.push({
      label: "续训",
      to: paths.alphaLabTraining("new") + "?parent=" + encodeURIComponent(id),
    });
  return links;
}

export function labActions(task: Task): Action[] | null {
  const { id, request, result, status } = task;
  if (!("formula_action" in request)) return null;
  const live = status === "running" || status === "queued";
  switch (request.formula_action) {
    case "conditioned_alpha_reselect": {
      const actions = [{ label: "查看重选", to: paths.alphaLabTraining(id) }];
      if (result?.alpha_lab_model === id)
        actions.push({ label: "查看候选", to: paths.alphaCandidates(id) });
      if (request.model_id)
        actions.push({
          label: "原候选档案",
          to: paths.alphaCandidates(request.model_id),
        });
      return actions;
    }
    case "conditioned_alpha_training": {
      const meta = task.training_summary;
      const published = result?.alpha_lab_model === id;
      const links = trainingLinks(
        id,
        published && !!meta?.checkpoint,
        published && !isPaused(task) && !!meta?.candidate_count,
      );
      if (!published && !live)
        links.push({ label: "复用配置", to: paths.reuseTraining(id) });
      return links;
    }
    case "conditioned_alpha_portfolio": {
      const model = request.model_id ?? result?.alpha_lab_model;
      if (
        !model ||
        (result?.alpha_lab_model && model !== result.alpha_lab_model)
      )
        return [];
      return [
        {
          label: live ? "查看回测进度" : "查看组合回测",
          to: paths.alphaPortfolio(model, id),
        },
      ];
    }
    case "conditioned_alpha_validation": {
      const model = request.model_id;
      const ids = request.candidate_ids ?? [];
      if (!model) return [];
      return [
        {
          label: live
            ? "查看补跑进度"
            : ids.length === 1
              ? "查看单因子回测"
              : "查看本批结果",
          to: paths.alphaCandidates(
            model,
            ids.length === 1 ? ids[0] : undefined,
            { validation: id },
          ),
        },
      ];
    }
    case "alpha_model_training": {
      const links = [{ label: "查看训练", to: paths.alphaModels(id) }];
      if (
        result &&
        "alpha_model" in result &&
        result.alpha_model?.checkpoint_sha256
      )
        links.push({ label: "续训", to: paths.alphaTrain(id) });
      return links;
    }
    default:
      return null;
  }
}
