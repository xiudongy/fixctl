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
export const home = (code) => (code === "zh" ? "/" : `/${code}/`);
