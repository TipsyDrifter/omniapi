import { Fragment, useCallback, useMemo } from "react";
import type { ModelEntry, ModelsResponse } from "@/api/types";
import { EFFORT_INFO } from "@/lib/catalog";
import { harnessClass, harnessName } from "@/lib/format";
import { channelLabel, cleanModelName } from "@/lib/modelDisplay";
import { ChannelSwitch, FavoriteStar, ModelCard } from "@/components/ModelCard";
import { ModelFilterBar, TEXT_CAPS, VendorHead, useModelFilter } from "@/components/ModelFilterBar";
import { recordRecentModel } from "@/store/settings";
import { Field } from "./Field";
import { TIERS, fmtPricing, type ModelSel } from "./draft";

const MAX_ROWS = 200;

/* 模型（雙層名片一統＋旁路通道切換＋★最愛與高視野）；replay 時整塊停用 */
export function ModelPicker(props: {
  data: ModelsResponse | null;
  list: ModelEntry[];
  idx: Map<string, ModelEntry>;
  error: string | null;
  sel: ModelSel;
  onSel: (s: ModelSel) => void;
  longtail: boolean;
  onLongtail: (v: boolean) => void;
  /** 重播：不呼叫模型 */
  replay: boolean;
  /** 選到的實際 id 與目錄那筆 */
  resolved: { id: string | null; entry: ModelEntry | null };
  /** 標出每個模型預設走的 harness（油墨方塊）；聊天情境不受 harness 限制，傳 false 改標 provider。預設 true */
  harnessMarks?: boolean;
  /** 思考強度（僅派工頁／新聊天頁開啟，不在設定與模型目錄出現） */
  effort?: string;
  onEffort?: (v: string) => void;
  effortOptions?: string[];
  /** 精簡上彈窗模式（聊天貼底換模型）：收斂廠商晶片數讓清單獲得最大高度 */
  compact?: boolean;
}) {
  const { data, list, idx, error, sel, onSel, longtail, onLongtail, replay, resolved, harnessMarks = true, effort = "", onEffort, effortOptions, compact = false } = props;
  // 篩選列：預設去重、★最愛＋最近使用＋AA 熱門排前、其餘依品牌分段；「顯示全部」＝加上未整理與跨通道重複項
  // 僅填邀請碼無個人 Key 時：聊天（!harnessMarks）凡 via_pass 皆點亮；派工（harnessMarks）則於方案開通 dispatch 時點亮
  const passDispatch = Boolean(data?.pass?.usable?.dispatch);
  const usable = useCallback(
    (m: ModelEntry) => {
      if (m.online === false) return false;
      if ((data?.providers?.[m.provider]?.configured ?? true) !== false) return true;
      if (m.via_pass) return harnessMarks ? passDispatch : true;
      return false;
    },
    [data, harnessMarks, passDispatch],
  );
  const providerOrder = useMemo(() => Object.keys(data?.providers ?? {}), [data]);
  const f = useModelFilter(list, {
    caps: TEXT_CAPS,
    usable,
    all: longtail,
    onAll: onLongtail,
    keep: sel.kind === "id" ? sel.id : undefined,
    providerLabels: data?.providers,
    providerOrder,
  });
  const shown = f.shown;
  const rows = shown.slice(0, MAX_ROWS);
  const hidden = f.hiddenByAll;
  const curatedCount = f.curatedCount;
  const tiers = data?.tiers ?? {};

  const pickEntry = (m: ModelEntry) => {
    if (replay) return;
    void recordRecentModel(m);
    onSel({ kind: "id", id: m.id });
  };

  const aside = replay ? "重播不呼叫模型、不計費" : data ? `已整理 ${curatedCount} · 全部 ${f.total}` : null;
  const resolvedChannels = resolved.entry ? f.usableChannelsOf(resolved.entry) : [];

  return (
    <Field lbl="Model" zh="模型" aside={aside} className={replay ? "dp-off" : undefined}>
      {error ? (
        <div className="warn">
          <b>讀不到模型清單</b>：{error}。仍可送出等級別名。
        </div>
      ) : null}
      {replay ? (
        <div className="warn">
          選了「重播（開發用）」：<b>不呼叫模型、不計費</b>，這一區的選擇不會送出。
        </div>
      ) : null}
      <fieldset className="dp-fs" disabled={replay}>
        <div className="dp-tiers" role="group" aria-label="等級">
          {(data?.tiers ? Object.keys(data.tiers) : TIERS).map((t) => {
            const id = tiers[t] ?? null;
            const e = id ? idx.get(id) ?? null : null;
            return (
              <button key={t} type="button" aria-pressed={!replay && sel.kind === "tier" && sel.tier === t} onClick={() => onSel({ kind: "tier", tier: t })}>
                <span className="lbl">{t}</span>
                <span className="mc-tier-name">{e ? cleanModelName(e.name, e.id) : id ?? (data ? "未設定" : "…")}</span>
                <span className="mc-tier-sub">
                  {!harnessMarks ? (
                    e ? (
                      <>
                        {channelLabel(e.provider, data?.providers)} · <span className="code">{e.id}</span>
                      </>
                    ) : null
                  ) : e?.harness ? (
                    <>
                      <span className={`hm ${harnessClass(String(e.harness))}`}>{harnessName(String(e.harness))}</span>
                      <span className="code">{e.id}</span>
                    </>
                  ) : e ? (
                    <span className="code">{e.id}</span>
                  ) : null}
                </span>
              </button>
            );
          })}
        </div>

        <ModelFilterBar
          f={f}
          placeholder="搜尋 id／名稱／廠商"
          allAlways
          allLabel="顯示全部"
          disabled={replay}
          vendorFold={compact ? 5 : undefined}
          count={shown.length > MAX_ROWS ? <>，列前 <span className="n">{MAX_ROWS}</span></> : null}
        />

        <div className={`dp-mlist${harnessMarks ? "" : " nohm"}`} role="listbox" aria-label="模型清單">
          {!data && !error ? <div className="dp-empty">讀取模型清單…</div> : null}
          {data && rows.length === 0 ? <div className="dp-empty">沒有符合的模型{f.filtered && (f.vendors.length || f.caps.length || f.usableOnly) ? "；試著拿掉一個篩選" : ""}{longtail ? "" : hidden ? `；按「顯示全部」還有 ${hidden} 筆（剛上線還沒整理的、OpenRouter）` : "；按「顯示全部」會加上剛上線還沒整理的模型與 OpenRouter"}</div> : null}
          {rows.map((m, i) => {
            const on = !replay && sel.kind === "id" && sel.id === m.id;
            const p = fmtPricing(m.pricing);
            const head = f.head(rows, i);
            const channels = !longtail ? f.usableChannelsOf(m) : [];
            const title = cleanModelName(m.name, m.id);
            const badges = (
              <>
                {m.online === false ? <span className="dp-tag">離線</span> : null}
                {m.status === "deprecated" ? (
                  <span className="dp-tag" title={m.replacement ? `官方建議改用 ${m.replacement}` : undefined}>
                    {m.shutdown ? `${m.shutdown} 關閉` : "即將關閉"}
                  </span>
                ) : m.status === "discovered" && m.provider !== "openrouter" ? (
                  <span className="dp-tag">未整理</span>
                ) : null}
              </>
            );
            const row = (
              <div
                key={`${m.provider}/${m.id}`}
                role="option"
                aria-selected={on}
                className="dp-mrow mc-row"
                onClick={() => pickEntry(m)}
                title={title}
                data-model={m.id}
              >
                <FavoriteStar active={f.isFavorite(m)} modelName={title} onToggle={() => f.toggleFavorite(m)} disabled={replay} />
                {harnessMarks ? <span className={`hm ${harnessClass(m.harness ? String(m.harness) : null)}`} title={m.harness ? harnessName(String(m.harness)) : "沒有 harness"} /> : null}
                <button type="button" className="mc-main" disabled={replay} onClick={(e) => { e.stopPropagation(); pickEntry(m); }}>
                  <ModelCard model={m} providerLabels={data?.providers} badges={badges} />
                </button>
                <span className="mc-r">
                  <ChannelSwitch
                    channels={channels}
                    current={m}
                    providerLabels={data?.providers}
                    priceOf={(ch) => fmtPricing(ch.pricing)}
                    onPick={(ch) => pickEntry(ch)}
                    disabled={replay}
                  />
                  <span className={p ? "dp-price n" : "dp-price none"}>{p ?? "未定價"}</span>
                </span>
              </div>
            );
            return head ? (
              <Fragment key={`h/${head.id}/${i}`}>
                <VendorHead label={head.label} count={head.count} />
                {row}
              </Fragment>
            ) : (
              row
            );
          })}
          {shown.length > MAX_ROWS ? <div className="dp-empty">還有 <span className="n">{shown.length - MAX_ROWS}</span> 筆沒列出，打字或挑廠商縮小範圍</div> : null}
        </div>
        <div className="dp-note">點整列一鍵選中最佳可用供應商；同時具備多家可用通道時可點右側小籤切換。點星號 ★ 釘選最愛會同步至所有視窗。價格為每百萬 token USD（輸入 / 輸出）。</div>
      </fieldset>

      {!replay ? (
        <div className="dp-chosen">
          <span className="lbl">送出</span>
          {resolved.entry ? (
            <>
              <span className="mc-chosen-name">{cleanModelName(resolved.entry.name, resolved.entry.id)}</span>
              {sel.kind === "tier" ? <span className="k">（{sel.tier}）</span> : null}
              <span className="k">
                {channelLabel(resolved.entry.provider, data?.providers)} · <span className="code">{resolved.entry.id}</span>
              </span>
              <ChannelSwitch
                channels={resolvedChannels}
                current={resolved.entry}
                providerLabels={data?.providers}
                priceOf={(ch) => fmtPricing(ch.pricing)}
                onPick={(ch) => pickEntry(ch)}
                compact
              />
            </>
          ) : (
            <>
              <span className="code">{sel.kind === "tier" ? sel.tier : sel.id}</span>
              {sel.kind === "tier" && resolved.id ? (
                <>
                  <span className="k">→</span>
                  <span className="code">{resolved.id}</span>
                </>
              ) : null}
              {data && sel.kind === "id" ? <span className="k">目錄裡沒有這筆，送出時由後端判斷</span> : null}
            </>
          )}
        </div>
      ) : null}
      {!replay && onEffort && effortOptions && effortOptions.length > 0 ? (
        <div className="dp-effort" role="group" aria-label="思考強度">
          <span className="lbl">思考強度</span>
          <div className="mk-seg mf-seg">
            <button type="button" aria-pressed={!effort} onClick={() => onEffort("")} title="交由模型或供應商預設決定">
              預設
            </button>
            {effortOptions.map((lv) => {
              const info = EFFORT_INFO[lv];
              return (
                <button key={lv} type="button" aria-pressed={effort === lv} onClick={() => onEffort(lv)} title={info ? `${lv}：${info.note}` : lv}>
                  {lv}
                </button>
              );
            })}
          </div>
          {effort && EFFORT_INFO[effort] ? <span className="dp-eff-note">{EFFORT_INFO[effort].note}</span> : null}
        </div>
      ) : null}
    </Field>
  );
}
