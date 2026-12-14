import { reactive, ref } from "vue";

export const useAdminSession = () => {
  const adminPassword = ref("");
  const auth = reactive({
    token: "open",
    sessionId: "open",
    expiresAt: "",
    loading: false,
    error: "",
    ready: true,
  });

  const authHeaders = () => ({});

  const handleAuthedError = () => {};

  const initAdminAuth = async () => {
    auth.token = "open";
    auth.sessionId = "open";
    auth.ready = true;
  };

  const loginAdmin = async () => true;

  const logoutAdmin = async () => {};

  return {
    adminPassword,
    auth,
    authHeaders,
    handleAuthedError,
    initAdminAuth,
    loginAdmin,
    logoutAdmin,
  };
};
