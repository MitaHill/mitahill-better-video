import { TRANSCRIPTION_LITE } from "./edition.js";

export const DEFAULT_CATEGORY = TRANSCRIPTION_LITE ? "transcribe" : "enhance";

export const CATEGORY_PATH = Object.freeze({
  enhance: "/enhance",
  transcribe: "/transcribe",
  chain: "/chain",
  admin: "/admin",
});

export const CATEGORY_TABS = Object.freeze([
  { key: "enhance", label: "增强" },
  { key: "transcribe", label: "转录" },
  { key: "chain", label: "任务链" },
  { key: "admin", label: "管理" },
]);

export const getCategoryByPath = (path) => {
  const normalized = (String(path || "").replace(/\/+$/, "") || "/");
  if (normalized === CATEGORY_PATH.enhance) return "enhance";
  if (normalized === CATEGORY_PATH.transcribe) return "transcribe";
  if (normalized === CATEGORY_PATH.chain) return "chain";
  if (normalized === CATEGORY_PATH.admin) return "admin";
  return DEFAULT_CATEGORY;
};
