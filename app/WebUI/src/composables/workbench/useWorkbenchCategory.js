import { ref } from "vue";
import { CATEGORY_PATH, DEFAULT_CATEGORY, getCategoryByPath } from "../../constants/workbench";

export const useWorkbenchCategory = () => {
  const activeCategory = ref(DEFAULT_CATEGORY);

  const switchCategory = (category) => {
    const safeCategory = Object.prototype.hasOwnProperty.call(CATEGORY_PATH, category) ? category : DEFAULT_CATEGORY;
    activeCategory.value = safeCategory;
    const targetPath = CATEGORY_PATH[safeCategory] || CATEGORY_PATH[DEFAULT_CATEGORY];
    if (window.location.pathname !== targetPath) {
      window.history.pushState({ category: safeCategory }, "", targetPath);
    }
  };

  const syncCategoryFromPath = () => {
    activeCategory.value = getCategoryByPath(window.location.pathname);
    const targetPath = CATEGORY_PATH[activeCategory.value] || CATEGORY_PATH[DEFAULT_CATEGORY];
    if (window.location.pathname !== targetPath) {
      window.history.replaceState({ category: activeCategory.value }, "", targetPath);
    }
  };

  const onPopState = () => {
    syncCategoryFromPath();
  };

  const initCategoryRouting = () => {
    syncCategoryFromPath();
    window.addEventListener("popstate", onPopState);
  };

  const disposeCategoryRouting = () => {
    window.removeEventListener("popstate", onPopState);
  };

  return {
    activeCategory,
    switchCategory,
    initCategoryRouting,
    disposeCategoryRouting,
  };
};
