/* 挑模型的篩選列（v1.4）：新對話頁／派工頁／聊天換模型（dispatch/ModelPicker）、生成頁四種表單（make/bits ModelList）、
   影片表單（make/VideoForm）共用同一組狀態與同一排控制項。
   預設＝熱門序：照 Artificial Analysis 各榜的名次（後端 catalog/popularity.py 給的 rank），不分廠商一條扁平清單；
   廠商是篩選條件（可多選），不是分組。排序切到「廠商」才按廠商分段（舊的看法，留給想要的人）。
   狀態不存網址、不存 localStorage：每次進頁都是熱門序、什麼都沒篩。 */
import { useDeferredValue, useMemo, useState, type ReactNode } from "react";
import type { AAMetrics, ModelEntry, RankBadgeInfo } from "@/api/types";
import { priceMain } from "@/lib/catalog";
import { canonicalModelKey, cleanModelName, isNonInteractiveVariant } from "@/lib/modelDisplay";
import { toggleFavoriteModel, useModelPrefs } from "@/store/settings";

export type ModelSort = "popular" | "vendor" | "price";
export const SORT_LABEL: Record<ModelSort, string> = { popular: "熱門", vendor: "廠商", price: "價格" };

/** 文字模型的能力 chips：型別裡保證是布林的那幾個（後端 ModelEntry.to_dict）；新對話頁、派工頁、設定頁共用 */
export const TEXT_CAPS: CapFilter<{ capabilities?: { vision?: boolean; pdf?: boolean; tools?: boolean } | null }>[] = [
  { key: "vision", label: "看圖", test: (m) => !!m.capabilities?.vision, title: "收圖片" },
  { key: "pdf", label: "收 PDF", test: (m) => !!m.capabilities?.pdf, title: "PDF 原樣送（不先轉文字）" },
  { key: "tools", label: "會用工具", test: (m) => !!m.capabilities?.tools, title: "能呼叫工具（聊天裡生圖、查資料）" },
];

/** 圖片模型的能力 chips：照生圖表單實際能送的（直連的 OpenAI、Google 都能改圖、一次一張來源圖；OpenRouter 的照名單的 max_references）。
   生成頁、聊天的換模型小窗、設定頁共用 */
export const IMAGE_CAPS: CapFilter<{ image_params?: { max_references: number } | null }>[] = [
  { key: "edit", label: "改圖", test: (m) => !m.image_params || m.image_params.max_references > 0, title: "收來源圖（有圖＝改圖）" },
  { key: "refs", label: "多張參考圖", test: (m) => (m.image_params?.max_references ?? 1) > 1, title: "來源圖之外還能再加參考圖" },
];

/** 生成頁的模型清單一多（經 OpenRouter 的圖片模型有幾十個）才出篩選列；小地方（聊天的換模型小窗、設定頁的挑選器）同一條線 */
export const FILTER_AT = 12;
/** 該不該出篩選列：清單超過 FILTER_AT 個，或有未整理的模型（要「顯示全部」那顆才看得到） */
export const needsFilterBar = (models: { status: string }[]) => models.length > FILTER_AT || models.some((m) => m.status === "discovered");

/** 篩得動的最小形狀（ModelEntry、GenModel 都符合） */
export interface FilterableModel {
  id: string;
  canonical_id?: string;
  modality?: string;
  provider: string;
  name?: string;
  status: string;
  vendor?: string;
  vendor_label?: string;
  rank?: number;
  popularity?: Record<string, number>;
  rank_badge?: RankBadgeInfo;
  aa_metrics?: AAMetrics | null;
  pricing?: unknown;
}

/** 一顆能力 chip：看圖、改圖、要首幀… */
export interface CapFilter<M> {
  key: string;
  label: string;
  test: (m: M) => boolean;
  title?: string;
}

export interface ModelFilterOptions<M> {
  /** 能力 chips（依模態；沒有就不出那一排） */
  caps?: CapFilter<M>[];
  /** 有給才出「只看可用」 */
  usable?: (m: M) => boolean;
  /** 「只看可用」一開始就按下（設定頁的挑選器：照 1.3 起的習慣先只列有 key 的） */
  usableDefault?: boolean;
  /** 「顯示全部（含未整理）」：預設只列整理過的（status 不是 discovered）。all／onAll 給了就是受控的 */
  all?: boolean;
  onAll?: (v: boolean) => void;
  /** 選中的那個永遠留在清單裡（搜尋、篩選都不把它藏起來） */
  keep?: string | null;
  /** 現在的順序（沒上榜的之間、同名次之間照它） */
  baseOrder?: (a: M, b: M) => number;
  /** 不管怎麼排都墊底的（影片：原廠已關閉） */
  sink?: (m: M) => boolean;
  /** 「價格」排序的鍵；預設取模型頁同一個主價格 */
  priceKey?: (m: M) => number | null;
  /** 直連供應商的顯示名（/api/models 的 providers）；沒有就用內建的那幾家 */
  providerLabels?: Record<string, { label?: string } | undefined>;
  /** 「廠商」排序的先後（目錄裡供應商的順序）；沒列到的照名稱 */
  providerOrder?: string[];
  /** 搜尋比對的字串；預設 id、名稱、供應商、原廠 */
  haystack?: (m: M) => string;
  /** 停用最愛／最近使用置頂（預設啟用，讀取 settings.json 跨視窗同步偏好） */
  disablePrefs?: boolean;
}

const KNOWN_LABEL: Record<string, string> = {
  openai: "OpenAI",
  anthropic: "Anthropic",
  google: "Google",
  deepseek: "DeepSeek",
  xai: "xAI",
  "x-ai": "xAI",
  minimax: "MiniMax",
  moonshot: "Moonshot",
  moonshotai: "Moonshot",
  zai: "Z.ai",
  "z-ai": "Z.ai",
  qwen: "Qwen",
  mistral: "Mistral",
  mistralai: "Mistral",
  openrouter: "OpenRouter",
  elevenlabs: "ElevenLabs",
  kie: "kie.ai (Suno)",
  meta: "Meta",
  "meta-llama": "Meta",
  "black-forest-labs": "Black Forest Labs",
  bytedance: "ByteDance",
  "bytedance-seed": "ByteDance",
  microsoft: "Microsoft",
  alibaba: "Alibaba",
  kwaivgi: "Kling",
  runway: "Runway",
  echo: "echo",
};

/** 原廠（AA 的 creator）：經 OpenRouter 的看名單寫的原廠或 id 前綴，直連的就是供應商本身 */
export function vendorOf(m: FilterableModel, labels?: ModelFilterOptions<FilterableModel>["providerLabels"]): { id: string; label: string } {
  let id = m.provider;
  let label: string | undefined;
  if (m.vendor) {
    id = m.vendor;
    label = m.vendor_label;
  } else if (m.provider === "openrouter" && m.id.includes("/")) id = m.id.replace(/^~/, "").split("/")[0];
  // 經 OpenRouter 的同一家跟直連的那家併成同一顆原廠 chip
  if (id === "bytedance-seed") id = "bytedance";
  if (id === "meta-llama") id = "meta";
  if (id === "x-ai") id = "xai";
  if (id === "z-ai") id = "zai";
  if (id === "moonshotai") id = "moonshot";
  if (id === "mistralai") id = "mistral";
  return { id, label: labels?.[id]?.label ?? KNOWN_LABEL[id] ?? label ?? id };
}

/** 跨通道去重鍵：同一模型在原廠直連與 OpenRouter 共享同一個 canonical key */
export function canonicalKeyOf(m: FilterableModel): string {
  const mod = m.modality ?? "";
  return `${mod}:${canonicalModelKey(m)}`;
}

const defaultHay = (m: FilterableModel) =>
  `${m.id} ${m.name ?? ""} ${cleanModelName(m.name, m.id)} ${m.provider} ${m.vendor_label ?? ""} ${m.vendor ?? ""}`.toLowerCase();
const defaultPrice = (m: FilterableModel) => priceMain(m as unknown as ModelEntry)?.key ?? null;
/** 同樣是榜首（文生影片第一、圖生影片第一）時，看另一張榜 */
const secondRank = (m: FilterableModel) => {
  const rs = Object.values(m.popularity ?? {}).sort((a, b) => a - b);
  return rs.length > 1 ? rs[1] : Infinity;
};

/** 只排一次，不篩：模型頁那類自己有篩選的地方用 */
export function byPopularity<M extends FilterableModel>(a: M, b: M): number {
  return (a.rank ?? Infinity) - (b.rank ?? Infinity) || secondRank(a) - secondRank(b);
}

export function useModelFilter<M extends FilterableModel>(models: M[], o: ModelFilterOptions<M> = {}) {
  const [q, setQ] = useState("");
  const dq = useDeferredValue(q.trim().toLowerCase());
  const [vendors, setVendors] = useState<string[]>([]);
  const [caps, setCaps] = useState<string[]>([]);
  const [usableOnly, setUsableOnly] = useState(!!o.usableDefault && !!o.usable);
  const [allOwn, setAllOwn] = useState(false);
  const [sort, setSort] = useState<ModelSort>("popular");
  const all = o.all ?? allOwn;
  const setAll = (v: boolean) => (o.onAll ? o.onAll(v) : setAllOwn(v));
  const hay = (o.haystack ?? defaultHay) as (m: M) => string;
  const capDefs = o.caps ?? [];
  const vOf = (m: M) => vendorOf(m, o.providerLabels);
  const prefs = useModelPrefs();
  const favList = o.disablePrefs ? [] : prefs.favorites;
  const recentList = o.disablePrefs ? [] : prefs.recent;

  const r = useMemo(() => {
    const favOrder = new Map<string, number>();
    favList.forEach((k, i) => {
      const nk = canonicalModelKey(k);
      if (nk && !favOrder.has(nk)) favOrder.set(nk, i);
    });
    const recentOrder = new Map<string, number>();
    recentList.forEach((k, i) => {
      const nk = canonicalModelKey(k);
      if (nk && !favOrder.has(nk) && !recentOrder.has(nk)) recentOrder.set(nk, i);
    });

    // 預設濾除 :batch 等非即時對話變體（除非搜尋框明確輸入 :batch）
    const allowBatch = dq.includes(":batch") || dq.includes(":offline");
    const liveModels = allowBatch ? models : models.filter((m) => !isNonInteractiveVariant(m.id));

    // 計算同款模型的所有通道與可用通道（供旁路切換小籤使用；不把 OmniAPI Pass 混入通道選單）
    const chanScore = (m: M) =>
      (!o.usable || o.usable(m) ? 100 : 0) +
      (m.provider !== "openrouter" ? 20 : 0) +
      (m.status === "current" ? 5 : m.status === "deprecated" ? 2 : 0);
    const channelsByKey = new Map<string, M[]>();
    for (const m of liveModels) {
      const k = canonicalKeyOf(m);
      const arr = channelsByKey.get(k) ?? [];
      arr.push(m);
      channelsByKey.set(k, arr);
    }
    const usableChannelsByKey = new Map<string, M[]>();
    for (const [k, arr] of channelsByKey) {
      const sorted = [...arr].sort((a, b) => chanScore(b) - chanScore(a));
      const seenProv = new Set<string>();
      const usableList: M[] = [];
      for (const item of sorted) {
        if (o.usable && !o.usable(item)) continue;
        if (seenProv.has(item.provider)) continue;
        seenProv.add(item.provider);
        usableList.push(item);
      }
      if (usableList.length >= 2) usableChannelsByKey.set(k, usableList);
    }

    const kept = o.keep ? liveModels.find((m) => m.id === o.keep) : undefined;
    const curatedBase = liveModels.filter((m) => m.status !== "discovered");
    const curatedRaw = kept && !curatedBase.includes(kept) ? [...curatedBase, kept] : curatedBase;
    // 預設每個模型只出現一次：優先留目前已選的 → 有可用 key 的通道 → 原廠直連 → current 狀態
    const dedupScore = (m: M) => (o.keep && m.id === o.keep ? 1000 : 0) + chanScore(m);
    const dedup = (arr: M[]): M[] => {
      const best = new Map<string, M>();
      for (const m of arr) {
        const k = canonicalKeyOf(m);
        const prev = best.get(k);
        if (!prev || dedupScore(m) > dedupScore(prev)) best.set(k, m);
      }
      return arr.filter((m) => best.get(canonicalKeyOf(m)) === m);
    };
    const curated = dedup(curatedRaw);
    const pool = all ? liveModels : curated;
    const passQ = (m: M) => !dq || hay(m).includes(dq);
    const passU = (m: M) => !usableOnly || !o.usable || o.usable(m);
    const passC = (m: M, extra?: string) => [...caps, ...(extra ? [extra] : [])].every((k) => capDefs.find((c) => c.key === k)?.test(m) ?? true);
    const passV = (m: M) => !vendors.length || vendors.includes(vOf(m).id);
    // base＝搜尋＋只看可用＋顯示全部；廠商的數字＝base∩能力，能力的數字＝base∩廠商∩（已選能力＋這一顆）
    const base = pool.filter((m) => passQ(m) && passU(m));
    const counts = new Map<string, { id: string; label: string; count: number }>();
    for (const m of base) {
      if (!passC(m)) continue;
      const v = vOf(m);
      const c = counts.get(v.id) ?? { ...v, count: 0 };
      c.count++;
      counts.set(v.id, c);
    }
    for (const id of vendors) if (!counts.has(id)) counts.set(id, { id, label: o.providerLabels?.[id]?.label ?? KNOWN_LABEL[id] ?? id, count: 0 });
    const vendorChips = [...counts.values()].sort((a, b) => b.count - a.count || a.label.localeCompare(b.label));
    const capChips = capDefs.map((c) => ({ key: c.key, label: c.label, title: c.title, count: base.filter((m) => passV(m) && passC(m, c.key)).length }));
    let rows = base.filter((m) => passV(m) && passC(m));
    if (kept && !rows.includes(kept)) {
      rows = all ? [kept, ...rows] : [kept, ...rows.filter((m) => canonicalKeyOf(m) !== canonicalKeyOf(kept))];
    }

    // 最近使用（扣除最愛後，最多置頂前 4 筆出現在目前清單中的模型）
    const recentTopKeys = new Set<string>();
    if (!o.disablePrefs && sort === "popular" && recentOrder.size > 0) {
      const matchedRecent = rows
        .map((m) => canonicalModelKey(m))
        .filter((k) => recentOrder.has(k))
        .sort((a, b) => (recentOrder.get(a) ?? 999) - (recentOrder.get(b) ?? 999));
      for (const k of matchedRecent) {
        recentTopKeys.add(k);
        if (recentTopKeys.size >= 4) break;
      }
    }

    const idx = new Map(liveModels.map((m, i) => [m, i]));
    const order = o.providerOrder ?? [];
    const vrank = (m: M) => {
      const v = vOf(m);
      const i = order.indexOf(v.id);
      return i < 0 ? order.length : i;
    };
    const price = (o.priceKey ?? defaultPrice) as (m: M) => number | null;
    const tie = (a: M, b: M) => (o.baseOrder ? o.baseOrder(a, b) : 0) || (idx.get(a) ?? 0) - (idx.get(b) ?? 0);
    const sunk = (m: M) => (o.sink?.(m) ? 1 : 0);
    const isFavModel = (m: M) => favOrder.has(canonicalModelKey(m));
    const isRecentModel = (m: M) => !isFavModel(m) && recentTopKeys.has(canonicalModelKey(m));
    const bucketOf = (m: M) => {
      if (sunk(m)) return 4;
      if (isFavModel(m)) return 0;
      if (isRecentModel(m)) return 1;
      if (m.rank != null) return 2;
      return 3;
    };
    const byBrand = (a: M, b: M) => vrank(a) - vrank(b) || vOf(a).label.localeCompare(vOf(b).label);
    const cmp =
      sort === "popular"
        ? (a: M, b: M) => {
            const ba = bucketOf(a);
            const bb = bucketOf(b);
            if (ba !== bb) return ba - bb;
            if (ba === 0) return (favOrder.get(canonicalModelKey(a)) ?? 0) - (favOrder.get(canonicalModelKey(b)) ?? 0) || tie(a, b);
            if (ba === 1) return (recentOrder.get(canonicalModelKey(a)) ?? 0) - (recentOrder.get(canonicalModelKey(b)) ?? 0) || tie(a, b);
            if (ba === 2) return byPopularity(a, b) || tie(a, b);
            return byBrand(a, b) || tie(a, b);
          }
        : sort === "vendor"
          ? (a: M, b: M) => sunk(a) - sunk(b) || byBrand(a, b) || byPopularity(a, b) || tie(a, b)
          : (a: M, b: M) => sunk(a) - sunk(b) || (price(a) ?? Infinity) - (price(b) ?? Infinity) || tie(a, b);
    const shown = [...rows].sort(cmp);
    // 「顯示全部」沒開時，搜得到但藏在未整理或重複通道裡的筆數
    const hiddenByAll = all || !dq ? 0 : liveModels.filter((m) => !curated.includes(m) && passQ(m)).length;
    const groupCount = new Map<string, number>();
    const tailGroupCount = new Map<string, number>();
    let favCount = 0;
    let recentCount = 0;
    let popCount = 0;
    for (const m of shown) {
      const vid = vOf(m).id;
      groupCount.set(vid, (groupCount.get(vid) ?? 0) + 1);
      const b = bucketOf(m);
      if (b === 0) favCount++;
      else if (b === 1) recentCount++;
      else if (b === 2) popCount++;
      else tailGroupCount.set(vid, (tailGroupCount.get(vid) ?? 0) + 1);
    }
    return {
      shown,
      vendorChips,
      capChips,
      curatedCount: curated.length,
      totalCount: liveModels.length,
      baseCount: base.filter((m) => passC(m)).length,
      hiddenByAll,
      groupCount,
      tailGroupCount,
      favCount,
      recentCount,
      popCount,
      favOrder,
      recentTopKeys,
      usableChannelsByKey,
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [models, all, dq, usableOnly, caps, vendors, sort, o.keep, o.usable, o.providerLabels, o.providerOrder, capDefs, favList, recentList, o.disablePrefs]);

  const toggle = (arr: string[], v: string) => (arr.includes(v) ? arr.filter((x) => x !== v) : [...arr, v]);
  const isFavorite = (m: M) => r.favOrder.has(canonicalModelKey(m));
  const usableChannelsOf = (m: M): M[] => {
    const list = r.usableChannelsByKey.get(canonicalKeyOf(m));
    return list && list.length >= 2 ? list : [];
  };
  const bucketOfRow = (m: M) => {
    if (o.sink?.(m)) return 4;
    if (r.favOrder.has(canonicalModelKey(m))) return 0;
    if (r.recentTopKeys.has(canonicalModelKey(m))) return 1;
    if (m.rank != null) return 2;
    return 3;
  };
  return {
    ...r,
    q,
    setQ,
    vendors,
    toggleVendor: (id: string) => setVendors((v) => toggle(v, id)),
    clearVendors: () => setVendors([]),
    caps,
    toggleCap: (k: string) => setCaps((c) => toggle(c, k)),
    usableOnly,
    setUsableOnly,
    hasUsable: !!o.usable,
    all,
    setAll,
    /** 未整理的有幾個（0＝不必出「顯示全部」） */
    discovered: r.totalCount - r.curatedCount,
    total: r.totalCount,
    sort,
    setSort,
    vendorOf: vOf,
    isFavorite,
    toggleFavorite: (m: M) => void toggleFavoriteModel(m),
    usableChannelsOf,
    /** 熱門（★ 最愛 → 最近使用 → AA 熱門 → 未上榜品牌分組）與「廠商」排序時第 i 列前面要不要插段落標題 */
    head: (rows: M[], i: number): { id: string; label: string; count: number } | null => {
      if (!rows[i]) return null;
      if (sort === "vendor") {
        const v = vOf(rows[i]);
        if (i > 0 && vOf(rows[i - 1]).id === v.id) return null;
        return { ...v, count: r.groupCount.get(v.id) ?? 0 };
      }
      if (sort === "popular") {
        const b = bucketOfRow(rows[i]);
        const prevB = i > 0 ? bucketOfRow(rows[i - 1]) : -1;
        if (b === 0) return prevB !== 0 ? { id: "__fav__", label: "★ 最愛（跨視窗同步）", count: r.favCount } : null;
        if (b === 1) return prevB !== 1 ? { id: "__recent__", label: "最近使用", count: r.recentCount } : null;
        if (b === 2) {
          if (prevB !== 2 && (r.favCount > 0 || r.recentCount > 0 || (r.shown.length >= 6 && r.popCount < r.shown.length))) {
            return { id: "__popular__", label: "熱門排行 · Artificial Analysis", count: r.popCount };
          }
          return null;
        }
        if (b === 3 && (r.favCount > 0 || r.recentCount > 0 || r.popCount > 0 || r.shown.length >= 6)) {
          const v = vOf(rows[i]);
          if (prevB === 3 && i > 0 && vOf(rows[i - 1]).id === v.id) return null;
          return { ...v, count: r.tailGroupCount.get(v.id) ?? 0 };
        }
      }
      return null;
    },
    filtered: vendors.length + caps.length + (usableOnly ? 1 : 0) + (dq ? 1 : 0) > 0,
  };
}

export type ModelFilter<M extends FilterableModel = FilterableModel> = ReturnType<typeof useModelFilter<M>>;

/** 廠商 chips 一次只列這麼多（其餘收在「＋N 家」裡，點開才全列） */
const VENDOR_FOLD = 8;

/** 篩選列本體：搜尋＋顯示全部＋筆數／排序＋只看可用／廠商（多選）／能力。
   allAlways：「顯示全部」永遠出現（新對話頁：OpenRouter 也在裡面）；否則只在有未整理的模型時出現 */
export function ModelFilterBar<M extends FilterableModel>({
  f,
  placeholder = "搜尋 id／名稱／廠商",
  allAlways = false,
  allLabel = "顯示全部（含未整理）",
  count,
  tail,
  disabled,
  autoFocus,
  vendorFold = VENDOR_FOLD,
}: {
  f: ModelFilter<M>;
  placeholder?: string;
  allAlways?: boolean;
  allLabel?: string;
  /** 筆數旁的補充（「，列前 200」） */
  count?: ReactNode;
  /** 排序那一排最右邊多放的東西（影片的「比較全部 →」） */
  tail?: ReactNode;
  disabled?: boolean;
  /** 打開就把游標放進搜尋框（設定頁原地展開的挑選器） */
  autoFocus?: boolean;
  /** 廠商 chips 先列幾家（小窗用少一點，其餘收在「＋N 家」） */
  vendorFold?: number;
}) {
  const [open, setOpen] = useState(false);
  const chips = f.vendorChips;
  const visible = open || chips.length <= vendorFold + 1 ? chips : chips.filter((c, i) => i < vendorFold || f.vendors.includes(c.id));
  const folded = chips.length - visible.length;
  return (
    <div className="mf-bar">
      <div className="mf-top">
        <input type="search" className="dp-in" placeholder={placeholder} value={f.q} onChange={(e) => f.setQ(e.target.value)} aria-label="搜尋模型" disabled={disabled} autoFocus={autoFocus} />
        <span className="dp-count">
          <span className="n">{f.shown.length}</span> 筆{count}
        </span>
      </div>
      <div className="mf-row" role="group" aria-label="排序與範圍">
        <span className="k">排序</span>
        <div className="mk-seg mf-seg" role="group" aria-label="排序">
          {(Object.keys(SORT_LABEL) as ModelSort[]).map((s) => (
            <button key={s} type="button" aria-pressed={f.sort === s} onClick={() => f.setSort(s)} disabled={disabled}>
              {SORT_LABEL[s]}
            </button>
          ))}
        </div>
        {f.hasUsable ? (
          <button type="button" className="wk-chip" aria-pressed={f.usableOnly} onClick={() => f.setUsableOnly(!f.usableOnly)} disabled={disabled}>
            只看可用
          </button>
        ) : null}
        {allAlways || f.discovered > 0 ? (
          <button type="button" className="wk-chip" aria-pressed={f.all} onClick={() => f.setAll(!f.all)} disabled={disabled} title={f.discovered ? `另有 ${f.discovered} 個還沒整理的` : undefined}>
            {allLabel}
          </button>
        ) : null}
        {tail}
      </div>
      {chips.length > 1 || f.vendors.length ? (
        <div className="dp-vendors mf-vendors" role="group" aria-label="廠商（可多選）">
          <button type="button" aria-pressed={!f.vendors.length} onClick={f.clearVendors} disabled={disabled}>
            全部 <span className="n">{f.baseCount}</span>
          </button>
          {visible.map((v) => (
            <button key={v.id} type="button" aria-pressed={f.vendors.includes(v.id)} onClick={() => f.toggleVendor(v.id)} disabled={disabled} data-vendor={v.id}>
              {v.label} <span className="n">{v.count}</span>
            </button>
          ))}
          {folded > 0 || open ? (
            <button type="button" className="mf-more" aria-expanded={open} onClick={() => setOpen(!open)} disabled={disabled}>
              {open ? "收起" : `＋${folded} 家`}
            </button>
          ) : null}
        </div>
      ) : null}
      {f.capChips.length ? (
        <div className="mf-row mf-caps" role="group" aria-label="能力">
          <span className="k">只看</span>
          {f.capChips.map((c) => (
            <button key={c.key} type="button" className="wk-chip" aria-pressed={f.caps.includes(c.key)} onClick={() => f.toggleCap(c.key)} title={c.title} disabled={disabled} data-cap={c.key}>
              {c.label} <i>{c.count}</i>
            </button>
          ))}
        </div>
      ) : null}
    </div>
  );
}

/** 「廠商」排序時的段落標題（黏在清單頂端） */
export function VendorHead({ label, count }: { label: string; count: number }) {
  return (
    <div className="dp-mgroup" role="presentation">
      <span className="zh">{label}</span>
      <span className="n">{count}</span>
    </div>
  );
}

/** 名次徽章：「AA #3」（與帕雷托最佳標記），滑過看榜名與分數；猜的對應沒有 rank_badge，就不出 */
export function RankBadge({ m }: { m: { rank_badge?: RankBadgeInfo; aa_metrics?: AAMetrics | null } }) {
  const b = m.rank_badge;
  const pc = !!m.aa_metrics?.pareto_cost;
  const pt = !!m.aa_metrics?.pareto_time;
  if (!b && !pc && !pt) return null;
  const score = b?.score == null ? "" : b.board === "text" ? `，指數 ${b.score}` : `，Elo ${Math.round(b.score)}`;
  const paretoNote = pc && pt ? "成本與耗時雙前緣" : pc ? "同級智慧單題成本最低" : "同級智慧單題耗時最快";
  return (
    <>
      {b ? (
        <span className={`aa-badge${b.rank <= 3 ? " aa-top" : ""}`} title={`Artificial Analysis ${b.label}榜第 ${b.rank} 名${score}`} data-rank={b.rank}>
          AA #{b.rank}
        </span>
      ) : null}
      {pc || pt ? (
        <span className="aa-badge aa-pareto" title={`Artificial Analysis 帕雷托最佳（${paretoNote}）`}>
          帕雷托
        </span>
      ) : null}
    </>
  );
}
