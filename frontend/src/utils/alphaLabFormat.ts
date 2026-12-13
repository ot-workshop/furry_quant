import type { Frequency } from "../api/alphaLab";
export const frequencies: Record<Frequency, string> = {
  fixed: "固定权重",
  daily: "按日调权",
  monthly: "按月调权",
  weekly: "按周调权",
};
export const pct = (value: number | null | undefined) =>
  value == null ? "—" : `${(100 * value).toFixed(2)}%`;
export const score = (value: number | null | undefined) =>
  value == null ? "—" : value.toFixed(3);
