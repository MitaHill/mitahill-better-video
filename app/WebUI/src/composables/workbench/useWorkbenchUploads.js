import { validateFiles } from "./utils.js";

const probeMedia = async (file, parseJsonSafe) => {
  const data = new FormData();
  data.append("file", file);
  const res = await fetch("/api/media/probe", { method: "POST", body: data });
  if (!res.ok) {
    const err = await parseJsonSafe(res);
    throw new Error(err.error || `探测失败: ${file.name}`);
  }
  return parseJsonSafe(res);
};

const VIDEO_EXTS = new Set(["mp4", "mov", "mkv", "avi", "webm", "m4v", "ts", "mpg", "mpeg", "flv", "wmv"]);
const AUDIO_EXTS = new Set(["mp3", "wav", "m4a", "aac", "flac", "ogg", "opus", "wma"]);
const IMAGE_EXTS = new Set(["jpg", "jpeg", "png", "webp", "bmp", "tif", "tiff", "gif"]);

const buildLocalMediaInfo = (file) => {
  const mime = String(file?.type || "").toLowerCase();
  const name = String(file?.name || "");
  const ext = name.includes(".") ? name.split(".").pop().toLowerCase() : "";
  const isAudioOnly = mime.startsWith("audio/") || (!mime.startsWith("video/") && AUDIO_EXTS.has(ext));
  const isVideo = mime.startsWith("video/") || VIDEO_EXTS.has(ext);
  return {
    filename: name,
    size_mb: Number(((file?.size || 0) / (1024 * 1024)).toFixed(2)),
    has_audio: isAudioOnly || isVideo,
    has_video: isVideo && !isAudioOnly,
  };
};

const detectEnhanceFileKind = (file) => {
  const mime = String(file?.type || "").toLowerCase();
  if (mime.startsWith("video/")) return "Video";
  if (mime.startsWith("image/")) return "Image";
  const name = String(file?.name || "").toLowerCase();
  const ext = name.includes(".") ? name.split(".").pop() : "";
  if (VIDEO_EXTS.has(ext)) return "Video";
  if (IMAGE_EXTS.has(ext)) return "Image";
  return "";
};

export const useWorkbenchUploads = ({
  enhanceForm,
  convertForm,
  convertMediaInfo,
  transcribeForm,
  transcribeMediaInfo,
  submitError,
  submitWarnings,
  parseJsonSafe,
  enforceCategory,
}) => {
  const onEnhanceFileChange = (event) => {
    const files = Array.from(event.target.files || []);
    if (files.length && !validateFiles(files)) {
      submitError.value = "文件名包含非法字符或过长，请重命名后上传。";
      enhanceForm.files = [];
      event.target.value = "";
      return;
    }
    enhanceForm.files = files;
    if (files.length) {
      const kinds = new Set(files.map(detectEnhanceFileKind).filter(Boolean));
      if (kinds.size === 1) {
        enhanceForm.inputType = Array.from(kinds)[0];
      }
    }
    if (typeof enforceCategory === "function") {
      enforceCategory("enhance");
    }
  };

  const onConvertMediaChange = async (event) => {
    submitError.value = "";
    submitWarnings.value = "";
    const files = Array.from(event.target.files || []);
    if (files.length && !validateFiles(files)) {
      submitError.value = "媒体文件名包含非法字符或过长。";
      convertForm.mediaFiles = [];
      convertMediaInfo.value = [];
      event.target.value = "";
      return;
    }

    convertForm.mediaFiles = files;
    convertMediaInfo.value = [];
    const probeErrors = [];

    for (const file of files) {
      try {
        const info = await probeMedia(file, parseJsonSafe);
        convertMediaInfo.value.push(info);
      } catch (error) {
        probeErrors.push(`${file.name}: ${error.message}`);
      }
    }

    if (probeErrors.length) {
      submitWarnings.value = `以下文件参数探测失败：${probeErrors.join("；")}`;
    }
    if (typeof enforceCategory === "function") {
      enforceCategory("convert");
    }
    event.target.value = "";
  };

  const onWatermarkImagesChange = (event) => {
    const files = Array.from(event.target.files || []);
    if (files.length && !validateFiles(files)) {
      submitError.value = "水印图片文件名包含非法字符或过长。";
      convertForm.watermarkImages = [];
      event.target.value = "";
      return;
    }
    convertForm.watermarkImages = files;
    if (typeof enforceCategory === "function") {
      enforceCategory("convert");
    }
  };

  let transcribeProbeSeq = 0;

  const onTranscribeMediaChange = async (event) => {
    submitError.value = "";
    submitWarnings.value = "";
    const files = Array.from(event.target.files || []);
    const seq = ++transcribeProbeSeq;
    if (files.length && !validateFiles(files)) {
      submitError.value = "转录媒体文件名包含非法字符或过长。";
      transcribeForm.mediaFiles = [];
      transcribeForm.mediaInfo = [];
      transcribeMediaInfo.value = [];
      event.target.value = "";
      return;
    }

    transcribeForm.mediaFiles = files;
    transcribeForm.mediaInfo = [];
    transcribeMediaInfo.value = [];
    if (transcribeForm.lowDataTransfer) {
      // 低数据传输模式下不在选文件阶段把原始视频上传到后端探测，仅记录本地基础信息。
      const localInfos = files.map(buildLocalMediaInfo);
      transcribeMediaInfo.value = localInfos;
      transcribeForm.mediaInfo = [...localInfos];
      if (typeof enforceCategory === "function") {
        enforceCategory("transcribe");
      }
      event.target.value = "";
      return;
    }

    const probeErrors = [];
    for (const file of files) {
      try {
        const info = await probeMedia(file, parseJsonSafe);
        if (seq !== transcribeProbeSeq) return;
        transcribeMediaInfo.value.push(info);
        transcribeForm.mediaInfo.push(info);
      } catch (error) {
        if (seq !== transcribeProbeSeq) return;
        transcribeForm.mediaInfo.push(null);
        probeErrors.push(`${file.name}: ${error.message}`);
      }
    }
    if (seq !== transcribeProbeSeq) return;
    if (probeErrors.length) {
      submitWarnings.value = `以下转录文件探测失败：${probeErrors.join("；")}`;
    }
    if (typeof enforceCategory === "function") {
      enforceCategory("transcribe");
    }
    event.target.value = "";
  };

  return {
    onEnhanceFileChange,
    onConvertMediaChange,
    onTranscribeMediaChange,
    onWatermarkImagesChange,
  };
};
