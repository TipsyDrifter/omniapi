import { Fragment, useCallback, useMemo } from "react";
import { Link } from "react-router-dom";
import type { ModelEntry, ModelsResponse, SettingsView } from "@/api/types";
import { callable, isRetired, isSunset, modelUsable, priceMain, TIER_NAMES, type Modality } from "@/lib/catalog";
import { harnessClass, harnessName } from "@/lib/format";
import { cleanModelName } from "@/lib/modelDisplay";
import { ChannelSwitch, FavoriteStar, ModelCard } from "@/components/ModelCard";
import { IMAGE_CAPS, ModelFilterBar, TEXT_CAPS, VendorHead, needsFilterBar, useModelFilter } from "@/components/ModelFilterBar";
import { recordRecentModel } from "@/store/settings";

/* 等級別名、預設模型那一列的雙層模型名片顯示，與原地展開的挑選器（統一 ModelCard＋★最愛＋旁路通道切換）。 */

export function ModelLine({ id, entry, data }: { id: string; entry: ModelEntry | null; data: ModelsResponse | null }) {
  if (!entry)
    return (
      <div className="ml">
        <span className="code">{id}</span>
        <span className="prov">{data ? "目錄裡沒有這筆" : "…"}</span>
      </div>
    );
  const pr = priceMain(entry);
  const h = entry.modality === "text" && entry.harness ? String(entry.harness) : null;
  return (
    <div className="ml mc-line">
      <ModelCard
        model={entry}
        providerLabels={data?.providers}
        showRank={false}
        badges={
          h ? (
            <span className={`hm ${harnessClass(h)}`} style={{ fontSize: "var(--fs-m11)" }}>
              {harnessName(h)}
            </span>
          ) : null
        }
      />
      {pr ? <span className="p">{pr.main}</span> : null}
    </div>
  );
}

const MAX_ROWS = 200;

type ChooserProps = {
  modality: Modality;
  current: string | null;
  withTiers: boolean;
  data: ModelsResponse | null;
  list: ModelEntry[];
  settings: SettingsView | null;
  onChoose: (v: string) => void;
};

/** 原地展開的挑選器：統一雙層名片、★最愛置頂、旁路通道切換與 8–10 列高視野 */
export function ModelChooser(props: ChooserProps) {
  const { modality, list } = props;
  const pool = useMemo(() => list.filter((m) => m.modality === modality && !isRetired(m)), [list, modality]);
  const long = needsFilterBar(pool);
  return <Chooser key={long ? "long" : "short"} {...props} pool={pool} long={long} />;
}

function Chooser({ modality, current, withTiers, data, settings, onChoose, pool, long }: ChooserProps & { pool: ModelEntry[]; long: boolean }) {
  const ok = useCallback((m: ModelEntry) => callable(modelUsable(m, settings, data)), [settings, data]);
  const providerOrder = useMemo(() => Object.keys(data?.providers ?? {}), [data]);
  const caps = modality === "text" ? TEXT_CAPS : modality === "image" ? IMAGE_CAPS : undefined;
  const f = useModelFilter(pool, { caps, usable: ok, usableDefault: long, keep: current, providerLabels: data?.providers, providerOrder });
  const shown = f.shown;
  const rows = shown.slice(0, MAX_ROWS);
  const hidden = f.usableOnly ? pool.filter((m) => !ok(m)).length : 0;
  const chooseEntry = (m: ModelEntry) => {
    void recordRecentModel(m);
    onChoose(m.id);
  };
  const tierRows = withTiers
    ? TIER_NAMES.map((t) => {
        const targetId = settings?.tiers[t]?.model ?? null;
        const targetEntry = targetId ? pool.find((x) => x.id === targetId) ?? null : null;
        return (
          <button
            key={t}
            type="button"
            className="pk-r"
            role="option"
            aria-selected={current === t}
            onClick={() => onChoose(t)}
            aria-label={`${t}（等級別名，現在是 ${targetId ?? "…"}）`}
          >
            <span>
              <span className="code">
                <b>{t}</b>
              </span>{" "}
              <span className="x-dim" style={{ fontSize: "var(--fs-m11)" }}>
                → {targetEntry ? `${cleanModelName(targetEntry.name, targetEntry.id)}（${targetEntry.id}）` : targetId ?? "…"}
              </span>
            </span>
            <span />
            <span />
          </button>
        );
      })
    : null;
  return (
    <div className="pk">
      {long ? (
        <ModelFilterBar
          f={f}
          placeholder={modality === "text" ? "搜尋 id／名稱／廠商" : "搜 id、名稱或原廠"}
          count={shown.length > MAX_ROWS ? <>，列前 <span className="n">{MAX_ROWS}</span></> : null}
          autoFocus
        />
      ) : null}
      <div className="pk-list" role="listbox" aria-label="模型">
        {withTiers ? (
          <>
            <div className="pk-g">
              等級別名<small>跟著上面的表走</small>
            </div>
            {tierRows}
            {rows.length && !f.head(rows, 0) ? (
              <div className="pk-g">
                模型<small>{f.sort === "popular" ? "照熱門排" : "照價格排"}</small>
              </div>
            ) : null}
          </>
        ) : null}
        {rows.map((m, i) => {
          const head = f.head(rows, i);
          const u = modelUsable(m, settings, data);
          const pr = priceMain(m);
          const tag = isSunset(m) ? (m.shutdown ? `${m.shutdown.slice(5)} 下架` : "快下架") : m.status === "discovered" ? "未整理" : null;
          const why = u === "off" ? "供應商停用中" : u === "none" ? "沒有 key" : u === "bad" ? "key 不通" : null;
          const channels = !f.all ? f.usableChannelsOf(m) : [];
          const title = cleanModelName(m.name, m.id);
          return (
            <Fragment key={`${m.provider}/${m.id}`}>
              {head ? <VendorHead label={head.label} count={head.count} /> : null}
              <div
                role="option"
                className={`pk-r mc-row${callable(u) ? "" : " dim"}`}
                aria-selected={current === m.id}
                onClick={() => chooseEntry(m)}
                title={title}
                data-model={m.id}
              >
                <FavoriteStar active={f.isFavorite(m)} modelName={title} onToggle={() => f.toggleFavorite(m)} />
                <button
                  type="button"
                  className="mc-main"
                  aria-label={[title, tag, why].filter(Boolean).join("，")}
                  onClick={(e) => { e.stopPropagation(); chooseEntry(m); }}
                >
                  <ModelCard
                    model={m}
                    providerLabels={data?.providers}
                    badges={tag ? <span className={`tg${m.status === "discovered" ? " def" : ""}`}>{tag}</span> : null}
                  />
                </button>
                <span className="mc-r">
                  <ChannelSwitch
                    channels={channels}
                    current={m}
                    providerLabels={data?.providers}
                    priceOf={(ch) => priceMain(ch)?.main ?? null}
                    onPick={(ch) => chooseEntry(ch)}
                  />
                  <span className="p">{pr ? pr.main : "未定價"}</span>
                </span>
              </div>
            </Fragment>
          );
        })}
        {!rows.length ? <div className="ml-empty">{data ? (f.usableOnly && hidden ? "有 key 的供應商裡沒有符合的模型；放開「只看可用」看全部" : "沒有符合的模型") : "讀取模型清單…"}</div> : null}
        {shown.length > MAX_ROWS ? (
          <div className="ml-empty">
            還有 <span className="n">{shown.length - MAX_ROWS}</span> 個沒列出，打字縮小範圍
          </div>
        ) : null}
      </div>
      <div className="pk-foot">
        <span>
          {hidden ? `另有 ${hidden} 個在沒有 key 或停用的供應商（放開「只看可用」就列出來）。` : null}
          點一下就存；點 ★ 可釘選常用最愛。完整名單與價格在{" "}
          <Link className="lnk" to="/models">
            模型頁
          </Link>
          。
        </span>
      </div>
    </div>
  );
}
