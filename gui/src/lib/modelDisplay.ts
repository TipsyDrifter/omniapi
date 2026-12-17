/* 全站模型名稱清洗、通道文案與跨通道正規化鍵（單一事實來源）。
   與後端 catalog/catalog.py 的 clean_model_name / canonical_model_id 對齊，
   確保無論來自目錄、即時探索、離線沙盒或舊快取，全站每一處都顯示一致的雙層名片。 */

const NON_INTERACTIVE_RE = /:(batch|offline)$/i;
const VENDOR_PREFIX_RE = /^([A-Za-z0-9][A-Za-z0-9 ._\-/&]{0,31}):\s+(.+)$/;
const RAW_SLUG_RE = /^[~a-z0-9][a-z0-9._/:+-]*$/;

const TOKEN_CASE: Record<string, string> = {
  gpt: "GPT",
  openai: "OpenAI",
  chatgpt: "ChatGPT",
  claude: "Claude",
  gemini: "Gemini",
  deepseek: "DeepSeek",
  qwen: "Qwen",
  glm: "GLM",
  grok: "Grok",
  kimi: "Kimi",
  minimax: "MiniMax",
  mistral: "Mistral",
  ministral: "Ministral",
  codestral: "Codestral",
  devstral: "Devstral",
  magistral: "Magistral",
  pixtral: "Pixtral",
  llama: "Llama",
  flux: "FLUX",
  tts: "TTS",
  stt: "STT",
  asr: "ASR",
  hd: "HD",
  xl: "XL",
  vl: "VL",
  moe: "MoE",
  ai: "AI",
  o1: "o1",
  o3: "o3",
  o4: "o4",
  r1: "R1",
  v1: "V1",
  v2: "V2",
  v3: "V3",
  v4: "V4",
  v5: "V5",
  v6: "V6",
  m1: "M1",
  m2: "M2",
  m3: "M3",
  m4: "M4",
  k1: "K1",
  k2: "K2",
  k3: "K3",
  pro: "Pro",
  mini: "Mini",
  nano: "Nano",
  lite: "Lite",
  flash: "Flash",
  plus: "Plus",
  max: "Max",
  ultra: "Ultra",
  turbo: "Turbo",
  coder: "Coder",
  thinking: "Thinking",
  reasoning: "Reasoning",
  preview: "Preview",
  exp: "Exp",
  free: "Free",
  omni: "Omni",
  sora: "Sora",
  veo: "Veo",
  wan: "Wan",
  kling: "Kling",
  lyria: "Lyria",
  eleven: "Eleven",
  suno: "Suno",
  seedream: "Seedream",
  imagen: "Imagen",
  recraft: "Recraft",
  whisper: "Whisper",
  transcribe: "Transcribe",
  sonnet: "Sonnet",
  opus: "Opus",
  haiku: "Haiku",
  fable: "Fable",
  mythos: "Mythos",
  sol: "Sol",
  astra: "Astra",
  luna: "Luna",
  terra: "Terra",
  carbon: "Carbon",
  neon: "Neon",
  argon: "Argon",
  hydrogen: "Hydrogen",
  chat: "Chat",
  reasoner: "Reasoner",
  instruct: "Instruct",
};

const HYPHEN_VERSION_HEADS = new Set(["GPT", "GLM", "o1", "o3", "o4"]);
const DOT_PAIR_FAMILIES = new Set(["Claude", "Sonnet", "Opus", "Haiku", "Fable", "Mythos", "Large", "Small", "Medium"]);

/** 供應商簡稱（用於副標與旁路通道小籤，保持俐落不冗長） */
const CHANNEL_SHORT: Record<string, string> = {
  openai: "OpenAI",
  anthropic: "Anthropic",
  google: "Google",
  deepseek: "DeepSeek",
  xai: "xAI",
  minimax: "MiniMax",
  moonshot: "Moonshot",
  zai: "Z.ai",
  qwen: "Qwen",
  mistral: "Mistral",
  elevenlabs: "ElevenLabs",
  kie: "kie.ai",
};

export function isNonInteractiveVariant(id: string): boolean {
  return NON_INTERACTIVE_RE.test((id || "").trim());
}

export function splitVendorPrefix(rawName: string | null | undefined): [string | null, string] {
  const text = (rawName ?? "").trim();
  if (!text) return [null, ""];
  const m = VENDOR_PREFIX_RE.exec(text);
  if (m && m[2].trim()) return [m[1].trim(), m[2].trim()];
  return [null, text];
}

function formatToken(tok: string): string {
  const low = tok.toLowerCase();
  if (low in TOKEN_CASE) return TOKEN_CASE[low];
  const m = /^([a-z]+)([0-9]+(?:\.[0-9]+)*)$/.exec(low);
  if (m) {
    const [, head, ver] = m;
    if (head in TOKEN_CASE) return `${TOKEN_CASE[head]}${ver}`;
    if (head.length === 1) return `${head.toUpperCase()}${ver}`;
    return `${head[0].toUpperCase()}${head.slice(1)}${ver}`;
  }
  if (/^\d+[bmk]$/.test(low)) return low.toUpperCase();
  if (/^\d+(?:\.\d+)*$/.test(low)) return low;
  return tok ? tok[0].toUpperCase() + tok.slice(1) : tok;
}

export function humanizeModelId(modelId: string): string {
  let s = (modelId || "").trim().replace(/^~/, "");
  if (!s) return "";
  if (s.includes("/")) s = s.slice(s.indexOf("/") + 1);
  let tag = "";
  if (s.includes(":")) {
    const idx = s.indexOf(":");
    const rawTag = s.slice(idx + 1).trim().toLowerCase();
    s = s.slice(0, idx);
    if (rawTag && rawTag !== "batch" && rawTag !== "offline") tag = formatToken(rawTag);
  }
  const parts = s.split(/[-_]+/).filter(Boolean);
  if (!parts.length) return modelId.trim();
  const formatted = parts.map(formatToken);
  const out: string[] = [];
  for (let i = 0; i < formatted.length; ) {
    const cur = formatted[i];
    if (HYPHEN_VERSION_HEADS.has(cur) && i + 1 < formatted.length && /^\d+(?:\.\d+)*$/.test(formatted[i + 1])) {
      out.push(`${cur}-${formatted[i + 1]}`);
      i += 2;
      continue;
    }
    if (
      /^\d{1,2}$/.test(cur) &&
      i + 1 < formatted.length &&
      /^\d{1,2}$/.test(formatted[i + 1]) &&
      out.some((w) => DOT_PAIR_FAMILIES.has(w))
    ) {
      out.push(`${cur}.${formatted[i + 1]}`);
      i += 2;
      continue;
    }
    out.push(cur);
    i += 1;
  }
  const result = out.join(" ");
  return tag ? `${result} (${tag})` : result;
}

/** 乾淨的大寫人類可讀模型名稱：自動剝除重複品牌前綴並美化連字號代號 */
export function cleanModelName(rawName: string | null | undefined, modelId: string): string {
  const [, stripped] = splitVendorPrefix(rawName);
  if (!stripped) return humanizeModelId(modelId);
  const mid = (modelId || "").trim();
  const bare = mid.replace(/^~/, "").split("/").pop() ?? mid;
  const low = stripped.toLowerCase();
  if (low === mid.toLowerCase() || low === bare.toLowerCase()) return humanizeModelId(modelId);
  if (RAW_SLUG_RE.test(stripped) && /[-_/]/.test(stripped)) return humanizeModelId(stripped);
  return stripped;
}

/** 統一的通道名稱：如「Anthropic 直連」「經 OpenRouter」「本機沙盒」 */
export function channelLabel(provider: string, providerLabels?: Record<string, { label?: string } | undefined>): string {
  if (provider === "openrouter") return "經 OpenRouter";
  if (provider === "echo") return "本機沙盒";
  if (provider in CHANNEL_SHORT) return `${CHANNEL_SHORT[provider]} 直連`;
  const raw = providerLabels?.[provider]?.label ?? provider;
  const concise = raw.replace(/\s*\([^)]*\)\s*$/, "").trim() || raw;
  return `${concise} 直連`;
}

/** 不含模態前綴的正規化模型鍵（跨直連與 OpenRouter 共享同一個最愛／最近記憶鍵） */
export function canonicalModelKey(m: { id: string; canonical_id?: string } | string): string {
  if (typeof m !== "string" && m.canonical_id) return m.canonical_id.trim().toLowerCase();
  let s = (typeof m === "string" ? m : m.id).trim().toLowerCase().replace(/^~/, "");
  if (s.includes("/")) s = s.slice(s.indexOf("/") + 1);
  if (s.includes(":")) s = s.slice(0, s.indexOf(":"));
  return s.replace(/\./g, "-");
}
