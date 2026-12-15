export const isFilenameSafe = (name) => {
  if (!name || name.length > 180) return false;
  if (name.includes("/") || name.includes("\\")) return false;
  return !/[\u0000-\u001f\u007f]/.test(name);
};

export const validateFiles = (files) => files.every((f) => isFilenameSafe(f.name));

export const parseJsonSafe = async (res) => {
  const contentType = res.headers.get("content-type") || "";
  if (contentType.includes("application/json")) return res.json();
  const text = await res.text();
  throw new Error(text || "服务返回非JSON响应。");
};

export const formatBool = (value) => (value ? "是" : "否");

export const requestTaskResume = async (taskId, parseResponse = parseJsonSafe) => {
  const response = await fetch(`/api/tasks/${encodeURIComponent(taskId)}/resume`, { method: "POST" });
  if (!response.ok) {
    const payload = await parseResponse(response);
    throw new Error(payload.error || "人工放行失败，请稍后重试。");
  }
};
