/* EpochDesk Research Cockpit i18n: zh / en runtime language switching & macOS bridge */

const I18n = (() => {
  const STORAGE_KEY = "epochdesk.lang";

  function normalize(v) {
    return String(v || "")
      .toLowerCase()
      .startsWith("en")
      ? "en"
      : "zh";
  }

  function initialLang() {
    try {
      const q = new URLSearchParams(location.search).get("lang");
      if (q) return normalize(q);
    } catch (_) {}
    try {
      const saved = localStorage.getItem(STORAGE_KEY);
      if (saved) return normalize(saved);
    } catch (_) {}
    return "zh";
  }

  let current = initialLang();
  let appliedLang = "";

  const getLang = () => current;
  const isEN = () => current === "en";
  const L = (zh, en) => (current === "en" ? en : zh);
  const locale = () => (current === "en" ? "en-US" : "zh-CN");

  function applyDom(force = false) {
    if (!force && appliedLang === current) return;
    appliedLang = current;
    document.documentElement.lang = current === "en" ? "en" : "zh-CN";
    document.querySelectorAll("[data-i18n-zh]").forEach((el) => {
      el.textContent = current === "en" ? el.dataset.i18nEn : el.dataset.i18nZh;
    });
    document.querySelectorAll("[data-i18n-title-zh]").forEach((el) => {
      el.title =
        current === "en" ? el.dataset.i18nTitleEn : el.dataset.i18nTitleZh;
    });
    document.querySelectorAll("[data-i18n-aria-zh]").forEach((el) => {
      el.setAttribute(
        "aria-label",
        current === "en" ? el.dataset.i18nAriaEn : el.dataset.i18nAriaZh,
      );
    });
    const btn = document.getElementById("btnLangToggle");
    if (btn) {
      btn.textContent = current === "en" ? "中" : "EN";
      btn.title = current === "en" ? "切换为简体中文" : "Switch UI to English";
      btn.setAttribute("aria-label", btn.title);
    }
  }

  function setLang(lang, { persist = true, notify = true } = {}) {
    const next = normalize(lang);
    const changed = next !== current;
    current = next;
    if (persist) {
      try {
        localStorage.setItem(STORAGE_KEY, current);
      } catch (_) {}
    }
    applyDom();
    if (notify && changed) {
      document.dispatchEvent(
        new CustomEvent("epochdesk-lang", { detail: current }),
      );
    }
    return current;
  }

  function toggle() {
    return setLang(current === "en" ? "zh" : "en");
  }

  window.setEpochDeskLang = function (lang) {
    return setLang(lang, { persist: true, notify: true });
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => applyDom(), { once: true });
  } else {
    applyDom();
  }

  return { getLang, isEN, setLang, toggle, applyDom, L, locale };
})();

const L = (zh, en) => I18n.L(zh, en);
