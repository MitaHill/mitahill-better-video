import { resolveSubmitter } from "./submission";

export const useWorkbenchSubmission = ({
  activeCategory,
  loading,
  submitError,
  submitWarnings,
  enhanceForm,
  convertForm,
  transcribeForm,
  taskIds,
  setStatusQuery,
  fetchStatus,
  joinRoom,
  parseJsonSafe,
  enforceCategory,
  prepareTranscribeUploadFiles,
  chain,
}) => {
  const submissionContext = {
    enforceCategory,
    enhanceForm,
    convertForm,
    transcribeForm,
      taskIds,
    setStatusQuery,
    submitWarnings,
    joinRoom,
    fetchStatus,
    parseJsonSafe,
    prepareTranscribeUploadFiles,
    chain,
  };

  const submitTask = async () => {
    submitError.value = "";
    submitWarnings.value = "";
    loading.submit = true;
    try {
      const submitter = resolveSubmitter(activeCategory.value);
      await submitter(submissionContext);
      return taskIds.value.length > 0;
    } catch (error) {
      submitError.value = error.message;
      return false;
    } finally {
      loading.submit = false;
    }
  };

  return {
    submitTask,
  };
};
