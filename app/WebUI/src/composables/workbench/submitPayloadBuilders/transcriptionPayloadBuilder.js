import { TRANSCRIPTION_LITE } from "../../../constants/edition.js";

export const buildTranscriptionTaskFormData = (transcribeForm, uploadFiles = null) => {
  const data = new FormData();
  const files = Array.isArray(uploadFiles) ? uploadFiles : transcribeForm.mediaFiles;
  files.forEach((file) => data.append("media_files", file));

  data.append("transcription_backend", transcribeForm.transcriptionBackend || (TRANSCRIPTION_LITE ? "elevenlabs" : "whisper"));
  data.append("transcribe_mode", transcribeForm.transcribeMode);
  data.append("subtitle_format", transcribeForm.subtitleFormat);
  data.append("language", transcribeForm.language);
  data.append("translate_to", transcribeForm.translateTo || "");
  data.append("translator_provider", transcribeForm.translateTo ? "openai_compatible" : "none");
  data.append("max_line_chars", String(transcribeForm.maxLineChars));
  if (!TRANSCRIPTION_LITE) {
    data.append("whisper_model", transcribeForm.whisperModel);
    data.append("temperature", String(transcribeForm.temperature));
    data.append("beam_size", String(transcribeForm.beamSize));
    data.append("best_of", String(transcribeForm.bestOf));
  }
  return data;
};
