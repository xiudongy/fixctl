// The one list of languages. Simplified Chinese lives at the root, the others under /<code>/, like the sister sites.
export const SITE = "https://fix.xiaoxiaodong.ai";
export const LANGS = [
  { code: "en", name: "English", html: "en" },
  { code: "zh", name: "简体中文", html: "zh-CN" },
  { code: "zh-hant", name: "繁體中文", html: "zh-Hant" },
  { code: "ja", name: "日本語", html: "ja" },
  { code: "ko", name: "한국어", html: "ko" },
  { code: "de", name: "Deutsch", html: "de" },
  { code: "fr", name: "Français", html: "fr" },
  { code: "es", name: "Español", html: "es" },
  { code: "pt", name: "Português", html: "pt-BR" },
  { code: "ru", name: "Русский", html: "ru" },
];
/** The files to load first. Chinese, Japanese and Korean use the font of the system. */
export const fonts = (code) => ["zh", "zh-hant", "ja", "ko"].includes(code) ? [] : code === "ru" ? ["onest-cyrillic", "onest-latin"] : ["funnel-display", "funnel-sans"];
/** How the page joins two translated pieces. */
export const joins = (code) => ["zh", "zh-hant", "ja"].includes(code) ? { colon: "：", comma: code === "ja" ? "、" : "，", gap: "" } : { colon: code === "fr" ? "\u00a0: " : ": ", comma: ", ", gap: " " };
export const home = (code) => (code === "zh" ? "/" : `/${code}/`);
