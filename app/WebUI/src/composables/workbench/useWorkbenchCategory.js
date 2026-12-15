import { ref } from "vue";
import { CATEGORY_PATH, DEFAULT_CATEGORY, getCategoryByPath } from "../../constants/workbench.js";

export const useWorkbenchCategory = () => {
  const activeCategory = ref(DEFAULT_CATEGORY);
  const chainId = ref("");

  const syncCategoryFromPath = () => {
    const { pathname, search } = window.location;
    activeCategory.value = getCategoryByPath(pathname);
    const id = new URLSearchParams(search).get("id");
    chainId.value = activeCategory.value === "chain" && /^\d{4}$/.test(id) ? id : "";
    const path = CATEGORY_PATH[activeCategory.value];
    if (pathname !== path) window.history.replaceState({}, "", path + search);
  };

  const navigate = (path) => {
    if (window.location.pathname + window.location.search !== path) window.history.pushState({}, "", path);
    syncCategoryFromPath();
  };

  const switchCategory = (category) => {
    if (category === activeCategory.value) return;
    navigate(Object.hasOwn(CATEGORY_PATH, category) ? CATEGORY_PATH[category] : CATEGORY_PATH[DEFAULT_CATEGORY]);
  };
  const openChain = (id) => navigate(id ? `/chain?id=${id}` : "/chain");

  const initCategoryRouting = () => {
    syncCategoryFromPath();
    window.addEventListener("popstate", syncCategoryFromPath);
  };

  const disposeCategoryRouting = () => window.removeEventListener("popstate", syncCategoryFromPath);
  return { activeCategory, chainId, openChain, switchCategory, initCategoryRouting, disposeCategoryRouting };
};
