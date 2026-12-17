/* 外觀與主題倉庫：拆分為「風格語言（Style）× 明暗模式（Mode：淺色／深色／跟隨系統）」雙軸架構。
   預設組合：孔版印務（riso）× 跟隨系統（system）。
   每套風格除了語意色票，亦各自擁有獨立的全站版面與元件結構語法（見 riso.css / kyo.css / studio.css / editorial.css / kyo-pages.css / studio-pages.css）。 */
import { useSyncExternalStore } from "react";

export type StyleId = "riso" | "kyo" | "studio";
export type AppearanceMode = "light" | "dark" | "system";
export type ColorScheme = "light" | "dark";
export type ThemeId = "d3" | "riso-dark" | "kyo-light" | "kyo-dark" | "studio-light" | "studio-dark";
export type ChatWidth = "standard" | "wide" | "full";

export interface ChatWidthMeta {
  id: ChatWidth;
  label: string;
  note: string;
}

export interface StyleMeta {
  id: StyleId;
  /** 風格全名 */
  name: string;
  /** 頂欄與行動端短稱 */
  short: string;
  /** 淺色變體名稱 */
  lightName: string;
  /** 深色變體名稱 */
  darkName: string;
  /** 設定頁說明 */
  note: string;
  /** 設定頁雙半色票預覽色（僅供預覽方塊呈現日夜對照） */
  preview: {
    lightBg: string;
    lightFg: string;
    lightAcc: string;
    darkBg: string;
    darkFg: string;
    darkAcc: string;
  };
}

export interface ModeMeta {
  id: AppearanceMode;
  label: string;
  note: string;
}

export const STYLES: StyleMeta[] = [
  {
    id: "riso",
    name: "孔版印務",
    short: "孔版",
    lightName: "孔版疊印",
    darkName: "暗室孔版",
    note: "雙色錯位套印、實墨框、打孔油墨票券與橡皮章",
    preview: {
      lightBg: "#e9ecee",
      lightFg: "#1f2330",
      lightAcc: "#ff48b0",
      darkBg: "#131419",
      darkFg: "#eceef4",
      darkAcc: "#38bdf8",
    },
  },
  {
    id: "kyo",
    name: "京・霜月",
    short: "霜月",
    lightName: "白練霜月",
    darkName: "宵墨霜月",
    note: "無框通透和紙與黒橡漆底、明朝體綴柿色點、和裝束帶",
    preview: {
      lightBg: "#f3eee1",
      lightFg: "#25231d",
      lightAcc: "#c86b3c",
      darkBg: "#181714",
      darkFg: "#ebe4d4",
      darkAcc: "#d97b4e",
    },
  },
  {
    id: "studio",
    name: "現代素箋",
    short: "素箋",
    lightName: "霧石素紙",
    darkName: "石墨暗場",
    note: "端正 IBM Plex 字體、充足留白與極簡水平細線，長時工作最省眼力",
    preview: {
      lightBg: "#f5f5f4",
      lightFg: "#1c1d20",
      lightAcc: "#386b99",
      darkBg: "#17181b",
      darkFg: "#e3e5e8",
      darkAcc: "#6499c7",
    },
  },
];

export const MODES: ModeMeta[] = [
  { id: "light", label: "淺色", note: "固定使用白晝色調" },
  { id: "dark", label: "深色", note: "固定使用夜間護眼色調" },
  { id: "system", label: "跟隨系統", note: "隨系統日夜自動切換" },
];

export const CHAT_WIDTHS: ChatWidthMeta[] = [
  { id: "standard", label: "標準", note: "約 800px · 長文對談最省眼力" },
  { id: "wide", label: "寬敞", note: "約 1040px · 適合閱讀程式碼與表格" },
  { id: "full", label: "滿版", note: "撐滿右欄全部可用空間" },
];

const STYLE_KEY = "omniapi.style";
const MODE_KEY = "omniapi.mode";
const CHAT_WIDTH_KEY = "omniapi.chatWidth";
const CHAT_SIDE_KEY = "omniapi.chatSideWidth";
const DISPATCH_SIDE_KEY = "omniapi.dispatchSideWidth";
const SIDE_COLLAPSED_KEY = "omniapi.sideCollapsed";
const LEGACY_KEY = "omniapi.theme";

export const DEFAULT_STYLE: StyleId = "riso";
export const DEFAULT_MODE: AppearanceMode = "system";
export const DEFAULT_CHAT_WIDTH: ChatWidth = "standard";
export const DEFAULT_CHAT_SIDE_WIDTH = 300;
export const MIN_CHAT_SIDE_WIDTH = 220;
export const MAX_CHAT_SIDE_WIDTH = 480;
export const DEFAULT_DISPATCH_SIDE_WIDTH = 310;
export const MIN_DISPATCH_SIDE_WIDTH = 230;
export const MAX_DISPATCH_SIDE_WIDTH = 480;

export interface AppearanceSnapshot {
  style: StyleId;
  mode: AppearanceMode;
  scheme: ColorScheme;
  themeId: ThemeId;
  chatWidth: ChatWidth;
}

const listeners = new Set<() => void>();
const mql = typeof window !== "undefined" && window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;

function isStyleId(v: string | null): v is StyleId {
  return v === "riso" || v === "kyo" || v === "studio";
}

function isMode(v: string | null): v is AppearanceMode {
  return v === "light" || v === "dark" || v === "system";
}

function isChatWidth(v: string | null): v is ChatWidth {
  return v === "standard" || v === "wide" || v === "full";
}

export function clampChatSideWidth(px: number): number {
  if (!Number.isFinite(px)) return DEFAULT_CHAT_SIDE_WIDTH;
  return Math.round(Math.min(MAX_CHAT_SIDE_WIDTH, Math.max(MIN_CHAT_SIDE_WIDTH, px)));
}

export function readChatSideWidth(): number {
  if (typeof window === "undefined") return DEFAULT_CHAT_SIDE_WIDTH;
  try {
    const raw = localStorage.getItem(CHAT_SIDE_KEY);
    if (!raw) return DEFAULT_CHAT_SIDE_WIDTH;
    return clampChatSideWidth(Number(raw));
  } catch {
    return DEFAULT_CHAT_SIDE_WIDTH;
  }
}

export function saveChatSideWidth(px: number): number {
  const clamped = clampChatSideWidth(px);
  try {
    localStorage.setItem(CHAT_SIDE_KEY, String(clamped));
  } catch {
    /* ignore */
  }
  return clamped;
}

export function clampDispatchSideWidth(px: number): number {
  if (!Number.isFinite(px)) return DEFAULT_DISPATCH_SIDE_WIDTH;
  return Math.round(Math.min(MAX_DISPATCH_SIDE_WIDTH, Math.max(MIN_DISPATCH_SIDE_WIDTH, px)));
}

export function readDispatchSideWidth(): number {
  if (typeof window === "undefined") return DEFAULT_DISPATCH_SIDE_WIDTH;
  try {
    const raw = localStorage.getItem(DISPATCH_SIDE_KEY);
    if (!raw) return DEFAULT_DISPATCH_SIDE_WIDTH;
    return clampDispatchSideWidth(Number(raw));
  } catch {
    return DEFAULT_DISPATCH_SIDE_WIDTH;
  }
}

export function saveDispatchSideWidth(px: number): number {
  const clamped = clampDispatchSideWidth(px);
  try {
    localStorage.setItem(DISPATCH_SIDE_KEY, String(clamped));
  } catch {
    /* ignore */
  }
  return clamped;
}

/* ---------- 派工與聊天共用的側邊欄收合狀態（Ctrl/Cmd + B） ---------- */
let sideCollapsedState: boolean = (() => {
  if (typeof window === "undefined") return false;
  try {
    return localStorage.getItem(SIDE_COLLAPSED_KEY) === "1";
  } catch {
    return false;
  }
})();

const sideListeners = new Set<() => void>();

export function setSideCollapsed(next: boolean): void {
  if (sideCollapsedState === next) return;
  sideCollapsedState = next;
  try {
    localStorage.setItem(SIDE_COLLAPSED_KEY, next ? "1" : "0");
  } catch {
    /* ignore */
  }
  sideListeners.forEach((l) => l());
}

export function toggleSideCollapsed(): void {
  setSideCollapsed(!sideCollapsedState);
}

function subSide(l: () => void): () => void {
  sideListeners.add(l);
  return () => sideListeners.delete(l);
}

export function useSideCollapsed(): [boolean, (v: boolean) => void, () => void] {
  const val = useSyncExternalStore(subSide, () => sideCollapsedState, () => false);
  return [val, setSideCollapsed, toggleSideCollapsed];
}

function systemScheme(): ColorScheme {
  return mql?.matches ? "dark" : "light";
}

function toThemeId(style: StyleId, scheme: ColorScheme): ThemeId {
  if (style === "riso") return scheme === "light" ? "d3" : "riso-dark";
  if (style === "kyo") return scheme === "light" ? "kyo-light" : "kyo-dark";
  return scheme === "light" ? "studio-light" : "studio-dark";
}

function readStored(): { style: StyleId; mode: AppearanceMode; chatWidth: ChatWidth } {
  if (typeof document === "undefined") {
    return { style: DEFAULT_STYLE, mode: DEFAULT_MODE, chatWidth: DEFAULT_CHAT_WIDTH };
  }
  try {
    let s = localStorage.getItem(STYLE_KEY);
    let m = localStorage.getItem(MODE_KEY);
    const cw = localStorage.getItem(CHAT_WIDTH_KEY);
    if (!s) {
      const legacy = localStorage.getItem(LEGACY_KEY);
      if (legacy === "i2") {
        s = "kyo";
        if (!m) m = "light";
      } else if (legacy === "d3") {
        s = "riso";
        if (!m) m = "light";
      }
    }
    const attrStyle = document.documentElement.getAttribute("data-style");
    const attrWidth = document.documentElement.getAttribute("data-chat-width");
    const style: StyleId = isStyleId(s) ? s : isStyleId(attrStyle) ? attrStyle : DEFAULT_STYLE;
    const mode: AppearanceMode = isMode(m) ? m : DEFAULT_MODE;
    const chatWidth: ChatWidth = isChatWidth(cw) ? cw : isChatWidth(attrWidth) ? attrWidth : DEFAULT_CHAT_WIDTH;
    return { style, mode, chatWidth };
  } catch {
    const attrStyle = document.documentElement.getAttribute("data-style");
    const attrScheme = document.documentElement.getAttribute("data-scheme");
    const attrWidth = document.documentElement.getAttribute("data-chat-width");
    return {
      style: isStyleId(attrStyle) ? attrStyle : DEFAULT_STYLE,
      mode: attrScheme === "dark" || attrScheme === "light" ? attrScheme : DEFAULT_MODE,
      chatWidth: isChatWidth(attrWidth) ? attrWidth : DEFAULT_CHAT_WIDTH,
    };
  }
}

let current: AppearanceSnapshot = (() => {
  const { style, mode, chatWidth } = readStored();
  const scheme: ColorScheme = mode === "system" ? systemScheme() : mode;
  return { style, mode, scheme, themeId: toThemeId(style, scheme), chatWidth };
})();

function applyToDom(snap: AppearanceSnapshot): void {
  if (typeof document === "undefined") return;
  const root = document.documentElement;
  root.setAttribute("data-style", snap.style);
  root.setAttribute("data-scheme", snap.scheme);
  root.setAttribute("data-theme", snap.themeId);
  root.setAttribute("data-chat-width", snap.chatWidth);
}

function updateSnapshot(style: StyleId, mode: AppearanceMode, chatWidth: ChatWidth, persist: boolean): void {
  const scheme: ColorScheme = mode === "system" ? systemScheme() : mode;
  const themeId = toThemeId(style, scheme);
  if (
    current.style === style &&
    current.mode === mode &&
    current.scheme === scheme &&
    current.themeId === themeId &&
    current.chatWidth === chatWidth
  ) {
    applyToDom(current);
    return;
  }
  current = { style, mode, scheme, themeId, chatWidth };
  applyToDom(current);
  if (persist) {
    try {
      localStorage.setItem(STYLE_KEY, style);
      localStorage.setItem(MODE_KEY, mode);
      localStorage.setItem(CHAT_WIDTH_KEY, chatWidth);
    } catch {
      /* 隱私瀏覽模式等無法寫入時忽略 */
    }
  }
  listeners.forEach((l) => l());
}

if (typeof document !== "undefined") {
  applyToDom(current);
  mql?.addEventListener("change", () => {
    if (current.mode === "system") {
      updateSnapshot(current.style, "system", current.chatWidth, false);
    }
  });
}

export function setStyle(style: StyleId): void {
  updateSnapshot(style, current.mode, current.chatWidth, true);
}

export function setMode(mode: AppearanceMode): void {
  updateSnapshot(current.style, mode, current.chatWidth, true);
}

export function setChatWidth(chatWidth: ChatWidth): void {
  updateSnapshot(current.style, current.mode, chatWidth, true);
}

function subscribe(l: () => void): () => void {
  listeners.add(l);
  return () => listeners.delete(l);
}

function getSnapshot(): AppearanceSnapshot {
  return current;
}

const SERVER_FALLBACK: AppearanceSnapshot = {
  style: DEFAULT_STYLE,
  mode: DEFAULT_MODE,
  scheme: "light",
  themeId: "d3",
  chatWidth: DEFAULT_CHAT_WIDTH,
};

export function useAppearance() {
  const snap = useSyncExternalStore(subscribe, getSnapshot, () => SERVER_FALLBACK);
  const styleMeta = STYLES.find((s) => s.id === snap.style) ?? STYLES[0];
  const variantName = snap.scheme === "dark" ? styleMeta.darkName : styleMeta.lightName;
  return {
    ...snap,
    styleMeta,
    variantName,
    setStyle,
    setMode,
    setChatWidth,
  };
}
