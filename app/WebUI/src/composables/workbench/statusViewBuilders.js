import { languageLabel } from "../../constants/transcriptionLanguages.js";
import { TRANSCRIPTION_LITE } from "../../constants/edition.js";
import { NODE_KIND_META } from "./workflowGraphCompiler.js";
import { formatBool } from "./utils.js";

const STAGE_LABELS = {
  merge: "合并分段中",
  processing: "处理中",
  pending: "排队中",
  failed: "失败",
  waiting: "等待上游",
  enhance: "增强处理中",
  prepare: "准备中",
  encode: "编码中",
  audio: "音频处理中",
  finalize: "后处理",
  transcribe: "语音识别中",
  transcribe_upload: "上传转录音频",
  transcribe_cloud: "云端转录中",
  write_subtitle: "写入字幕",
  translate: "翻译中",
  render_video: "封装字幕视频",
  package: "封装处理中",
  completed: "已完成",
  paused: "等待确认",
  skipped: "已跳过",
};

export const resolveStageLabel = (stage, category = "") => {
  const safeStage = String(stage || "").trim().toLowerCase();
  if (safeStage && STAGE_LABELS[safeStage]) {
    return STAGE_LABELS[safeStage];
  }
  // stage 为空时，根据任务类别兜底一个大类标签。
  // 这样旧任务或非实时事件来源仍然能显示一条可读状态，而不是直接空白。
  const safeCategory = String(category || "").trim().toLowerCase();
  if (safeCategory === "enhance") return "增强处理中";
  if (safeCategory === "convert") return "处理中";
  if (safeCategory === "transcribe") return "转录处理中";
  return "";
};

export const categoryLabel = (kind) => NODE_KIND_META[kind]?.label || "子任务";
export const codecLabel = (codec) => ({
  h264: "H.264", h265: "H.265", hevc: "H.265", av1: "AV1", preserve: "保持原始",
})[codec] || "原编码";
export const containerLabel = (format) => ({
  preserve: "保持原始", mp4: "通用视频", mkv: "多轨视频", mov: "苹果视频",
})[format] || "其他格式";
export const enhanceModelLabel = (name) => ({
  "realesrgan-x4plus": "通用高清",
  "realesrgan-x4plus-anime": "二次元",
  "realesr-animevideov3": "二次元视频快速",
  "realesr-general-x4v3": TRANSCRIPTION_LITE ? "通用高清（推荐）" : "通用快速",
  "realesr-general-x4v3-int8": "通用快速",
  "real-hat-gan-x4": "高质量真实图像",
})[name] || "原模型";

export const whisperModelLabel = (name) => {
  const match = /^(tiny|base|small|medium|large)(?:-v(\d+))?(-turbo)?(?:-q(\d+)_\d+)?(\.en)?$/.exec(name);
  if (!match) return "原模型";
  const [, size, version, turbo, bits, english] = match;
  return [
    { tiny: "微型", base: "基础型", small: "小型", medium: "中型", large: "大型" }[size],
    version && `第 ${version} 版`, turbo && "加速版", bits && `${bits} 位量化`, english && "英语专用",
  ].filter(Boolean).join(" · ");
};

export const buildParamRows = (status) => {
  const params = status?.task_params || {};
  // 这里刻意做成“每类任务一张独立表”，而不是把所有字段平铺到一个超长列表。
  // 状态页的目标是快速回忆任务配置，不是复刻提交表单。
  if (status?.task_category === "gate") {
    return [
      { label: "任务类别", value: "人工确认" },
      { label: "确认备注", value: params.note || "-" },
    ];
  }
  if (status?.task_category === "condition") {
    return [{ label: "任务类别", value: "条件判断" }];
  }
  if (params.task_category === "convert") {
    return [
      { label: "任务类别", value: "视频转换" },
      { label: "转换类型", value: params.convert_mode === "export_frames" ? "导出图片帧" : "视频转码" },
      { label: "输出格式", value: containerLabel(params.output_format) },
      { label: "视频编码", value: codecLabel(params.video_codec) },
      { label: "帧率", value: params.frame_rate || "保持原始" },
      { label: "反交错", value: formatBool(params.deinterlace) },
      { label: "左右颠倒", value: formatBool(params.flip_horizontal) },
      { label: "上下颠倒", value: formatBool(params.flip_vertical) },
      { label: "二次编码", value: formatBool(params.second_pass_reencode) },
      { label: "水印文字", value: formatBool(params.watermark_enable_text) },
      { label: "水印图片", value: formatBool(params.watermark_enable_image) },
      { label: "标题", value: params.meta_title || "-" },
      { label: "作者", value: params.meta_author || "-" },
    ];
  }
  if (params.task_category === "transcribe") {
    const transcriptionBackend = params.transcription_backend || "whisper";
    const modeLabelMap = {
      subtitle_zip: "字幕与文本",
      subtitled_video: "带字幕视频（单视频直出 / 批量压缩包）",
      subtitle_and_video_zip: "字幕与视频（统一压缩包）",
    };
    const providerLabelMap = {
      none: "不启用",
      openai_compatible: "兼容接口",
    };
    return [
      { label: "任务类别", value: "视频转录" },
      { label: "转录引擎", value: transcriptionBackend === "elevenlabs" ? "ElevenLabs" : "Whisper" },
      { label: "转录类型", value: modeLabelMap[params.transcribe_mode] || "-" },
      { label: "字幕格式", value: params.subtitle_format === "vtt" ? "网页字幕" : "通用字幕" },
      ...(transcriptionBackend === "whisper" ? [{ label: "Whisper 模型", value: whisperModelLabel(params.whisper_model) }] : []),
      { label: "语言", value: languageLabel(params.language || "auto") },
      { label: "翻译到", value: languageLabel(params.translate_to) },
      { label: "翻译提供器", value: providerLabelMap[params.translator_provider] || "-" },
      ...(transcriptionBackend === "whisper"
        ? [
            { label: "温度", value: params.temperature ?? "-" },
            { label: "搜索宽度", value: params.beam_size ?? "-" },
            { label: "候选数量", value: params.best_of ?? "-" },
          ]
        : []),
      { label: "最大行宽", value: params.max_line_chars ?? "-" },
    ];
  }

  return [
    { label: "任务类别", value: "视频增强" },
    { label: "输入类型", value: params.input_type === "Image" ? "图片" : "视频" },
    { label: "模型", value: enhanceModelLabel(params.model_name) },
    { label: "放大倍率", value: params.upscale ? `${params.upscale} 倍` : "-" },
    { label: "切片大小", value: params.tile ?? "-" },
    { label: "降噪强度", value: params.denoise_strength ?? "-" },
    { label: "输出编码", value: codecLabel(params.output_codec) },
    { label: "编码质量", value: params.crf ?? "-" },
  ];
};

export const buildProgressDetails = () => {
  // 实时状态已经由 StatusProgressSummary 的矩形信息卡展示。
  // 这里保留函数接口，避免改动调用链，但不再生成重复的文字摘要。
  return "";
};

export const resolveStatusClass = (status) => {
  if (!status) return "status-pending";
  const map = {
    PENDING: "status-pending",
    PROCESSING: "status-processing",
    COMPLETED: "status-completed",
    FAILED: "status-failed",
    PAUSED: "status-paused",
    SKIPPED: "status-skipped",
  };
  return map[status.status] || "status-pending";
};

const STATUS_LABELS = {
  WAITING: "等待上游",
  PENDING: "排队中",
  PROCESSING: "处理中",
  COMPLETED: "已完成",
  FAILED: "失败",
  PAUSED: "等待确认",
  SKIPPED: "已跳过",
};

export const statusText = (status) => STATUS_LABELS[status] || "未知状态";
