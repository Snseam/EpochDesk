/* EpochDesk Research Cockpit: shared Markdown editor (vendored Vditor, works offline) */

const MdEditor = (() => {
  const CDN = "/vendor/vditor";
  const TOOLBAR = [
    "headings",
    "bold",
    "italic",
    "strike",
    "|",
    "list",
    "ordered-list",
    "check",
    "quote",
    "line",
    "code",
    "inline-code",
    "link",
    "table",
    "|",
    "undo",
    "redo",
    "|",
    "edit-mode",
  ];
  const live = new Set();
  let loading = null;

  function ensureCss(href) {
    if (document.querySelector(`link[href="${href}"]`)) return;
    const link = document.createElement("link");
    link.rel = "stylesheet";
    link.href = href;
    document.head.appendChild(link);
  }

  function loadVditor() {
    ensureCss(`${CDN}/dist/index.css`);
    if (window.Vditor) return Promise.resolve(window.Vditor);
    loading ||= new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = `${CDN}/dist/index.min.js`;
      script.onload = () => resolve(window.Vditor);
      script.onerror = () => {
        loading = null;
        script.remove();
        reject(
          new Error(
            L(
              `无法加载 ${script.src}，请确认 research_ui/vendor/vditor 随 Research Server 一起部署`,
              `Failed to load ${script.src}. Ensure research_ui/vendor/vditor is deployed with Research Server.`,
            ),
          ),
        );
      };
      document.head.appendChild(script);
    });
    return loading;
  }

  const isDark = () =>
    document.documentElement.getAttribute("data-theme") !== "light";

  function themeArgs(dark) {
    return [
      dark ? "dark" : "classic",
      dark ? "dark" : "light",
      dark ? "github-dark" : "github",
      `${CDN}/dist/css/content-theme`,
    ];
  }

  function linkHref(el) {
    if (!el) return "";
    return el.tagName === "A"
      ? el.getAttribute("href") || ""
      : el.textContent || "";
  }

  function options(opts, dark, onReady) {
    return {
      cdn: CDN,
      lang: "zh_CN",
      icon: "ant",
      mode: "ir",
      value: opts.value || "",
      placeholder: opts.placeholder || "",
      height: opts.height || "auto",
      minHeight: opts.minHeight ?? 240,
      theme: themeArgs(dark)[0],
      cache: { enable: false },
      toolbar: TOOLBAR,
      toolbarConfig: { pin: true },
      preview: {
        theme: { current: themeArgs(dark)[1], path: themeArgs(dark)[3] },
        hljs: { style: themeArgs(dark)[2] },
        math: { engine: "KaTeX" },
      },
      hint: { extend: opts.hints || [] },
      link: { isOpen: false, click: (el) => opts.onLink?.(linkHref(el)) },
      input: (value) => opts.onInput?.(value),
      focus: () => opts.onFocus?.(),
      blur: () => opts.onBlur?.(),
      after: onReady,
    };
  }

  // Resolves with the Vditor instance once Lute and the toolbar are ready.
  async function create(host, opts = {}) {
    const Vditor = await loadVditor();
    host.classList.add("md-editor");
    return new Promise((resolve) => {
      let editor = null;
      const onReady = () =>
        queueMicrotask(() => {
          live.add(editor);
          resolve(editor);
        });
      editor = new Vditor(host, options(opts, isDark(), onReady));
    });
  }

  function destroy(editor) {
    if (!editor) return;
    live.delete(editor);
    try {
      editor.destroy();
    } catch (_) {
      // The host element may already be detached; nothing left to clean up.
    }
  }

  document.addEventListener("epochdesk-theme", () => {
    const args = themeArgs(isDark());
    live.forEach((editor) => editor.setTheme(...args));
  });

  return { create, destroy };
})();
