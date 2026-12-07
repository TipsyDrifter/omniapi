import { useMemo, useState, type ReactNode } from "react";
import type { Costs, RunsLedger } from "@/api/types";
import { harnessClass, harnessName, usd } from "@/lib/format";
import { selectHistory, useBoard } from "@/store/board";
import { computeRunsLedger, dayAxis, today } from "./ledger";
import { EstMark } from "@/components/EstMark";

/* 兩本帳：看板右側 .costs 側欄（精簡預設視圖）與 /costs 費用頁（interactive 分段子頁：Agent／模態／模型／依日）。
   派工帳＝runs 表 harness 自報 cost_usd；聊天・生成帳＝calls 表 OmniAPI 工具呼叫計費。口徑不同，不可相加。 */

export interface DayRow {
  day: string;
  n: number;
  cost: number;
  cost_estimated?: boolean;
}

export function DayStrip({ axis, has, rangeLabel }: { axis: string[]; has: Set<string>; rangeLabel?: string }) {
  if (!axis.length) return null;
  return (
    <>
      <div className="days" style={axis.length !== 30 ? { gridTemplateColumns: `repeat(${axis.length}, 1fr)` } : undefined}>
        {axis.map((d) => (
          <i key={d} className={has.has(d) ? "has" : undefined} title={has.has(d) ? `${d} 有資料` : `${d} 無資料`} />
        ))}
      </div>
      <div className="days-leg">
        <span className="n">{axis[0].slice(5)}</span>
        <span>{rangeLabel ?? <><span className="n">{axis.length}</span> 天</>}</span>
        <span className="n">{axis[axis.length - 1].slice(5)}</span>
      </div>
    </>
  );
}

export function DayRows({ rows, unit }: { rows: DayRow[]; unit: string }) {
  if (!rows.length) return <div className="def" style={{ marginTop: 12 }}>這段期間沒有逐日紀錄。</div>;
  const max = Math.max(0, ...rows.map((r) => r.cost));
  return (
    <ul className="dayrows">
      {rows.map((r) => (
        <li key={r.day}>
          <span className="n">{r.day}</span>
          <span className="bar">
            <i style={{ width: `${max ? (r.cost / max) * 100 : 0}%` }} />
          </span>
          <span className="v">
            {usd(r.cost)}
            <EstMark x={r} sum />
            <small>
              <span className="n">{r.n}</span> {unit}
            </small>
          </span>
        </li>
      ))}
    </ul>
  );
}

export interface BrkRow {
  key: string;
  label: string;
  /** harness 代號：有值＝長條與標記用該 harness 油墨 */
  harness?: string;
  /** null＝未回報（長條留空，不當 0） */
  value: number | null;
  n: number;
  unit?: string;
  /** 另計未回報的筆數（部分回報時顯示） */
  unreported?: number;
  /** 合計含照單價預估的（聊天・生成帳） */
  estimated?: boolean;
  onClick?: () => void;
}

/** 拆解長條 */
export function Brk({ rows }: { rows: BrkRow[] }) {
  const max = Math.max(0, ...rows.map((r) => r.value ?? 0));
  return (
    <ul className="brk">
      {rows.map((r) => (
        <li key={r.key} className={r.onClick ? "clickable" : undefined} onClick={r.onClick}>
          <span className={r.harness ? `lb hm ${harnessClass(r.harness)}` : "lb"} title={r.label}>
            {r.label}
          </span>
          <span className="bar">
            {r.value != null && <i className={r.harness ? harnessClass(r.harness) : undefined} style={{ width: `${max ? (r.value / max) * 100 : 0}%` }} />}
          </span>
          <span className="v">
            {r.value == null ? <span className="nil">未回報</span> : usd(r.value)}
            {r.value != null ? <EstMark x={{ cost_estimated: r.estimated, model: r.key }} /> : null}
            <small>
              <span className="n">{r.n}</span> {r.unit ?? "筆"}
            </small>
            {r.value != null && r.unreported ? (
              <small>
                未回報 <span className="n">{r.unreported}</span>
              </small>
            ) : null}
          </span>
        </li>
      ))}
    </ul>
  );
}

const money = (v: number) => (
  <span className="big">
    <small>$</small>
    {v.toFixed(4)}
  </span>
);

const MOD_LABELS: Record<string, string> = {
  text: "文字・聊天",
  image: "圖片",
  speech: "語音",
  music: "音樂",
  transcription: "逐字稿",
  video: "短片",
  other: "其他",
};

type RunsTab = "harness" | "model" | "day";
type CallsTab = "modality" | "model" | "day";

/** 派工帳卡片 */
export function RunsLedgerCard({
  ledger,
  axis,
  estimated,
  sampleN,
  interactive = false,
  rangeLabel,
  children,
}: {
  ledger: RunsLedger;
  axis: string[];
  estimated: boolean;
  sampleN?: number;
  interactive?: boolean;
  rangeLabel?: string;
  children?: ReactNode;
}) {
  const [tab, setTab] = useState<RunsTab>("harness");

  const harnessRows: BrkRow[] = ledger.by_harness.map((h) => ({
    key: h.harness,
    label: harnessName(h.harness),
    harness: h.harness,
    value: h.cost,
    n: h.n,
    unreported: h.unreported,
  }));

  const modelRows: BrkRow[] = (ledger.by_model ?? []).map((m) => ({
    key: m.model,
    label: m.model === "?" ? "?（未標模型）" : m.model,
    harness: m.harness ?? undefined,
    value: m.cost,
    n: m.n,
    unreported: m.unreported,
  }));

  const has = new Set(ledger.by_day.map((d) => d.day));
  return (
    <div className="ledger">
      <div className="lh">
        <h3>派工帳</h3>
        <span className="src">runs · cost_usd{estimated ? " · 前端試算" : ""}</span>
      </div>
      <div className="def">
        每派一次工，由執行的 Agent 回報總費用
        {estimated ? `（舊版服務未提供彙總，改以已載入的 ${sampleN ?? 0} 筆紀錄試算）` : ""}
      </div>
      <div className="total">
        {money(ledger.total.cost)}
        <span className="tn">
          <span className="n">{ledger.total.n}</span> 筆委託
          <br />
          <span className="n">{ledger.total.unreported}</span> 筆未回報費用
        </span>
      </div>
      <DayStrip axis={axis} has={has} rangeLabel={rangeLabel} />
      {interactive ? (
        <>
          <div className="ledger-tabs">
            <div className="sim" role="group" aria-label="派工帳分類視角">
              <button type="button" aria-pressed={tab === "harness"} onClick={() => setTab("harness")}>
                依 Agent
              </button>
              <button type="button" aria-pressed={tab === "model"} onClick={() => setTab("model")}>
                依模型
              </button>
              <button type="button" aria-pressed={tab === "day"} onClick={() => setTab("day")}>
                依日期
              </button>
            </div>
            <span className="ledger-subcnt">
              {tab === "harness"
                ? `${harnessRows.length} 個執行器`
                : tab === "model"
                  ? `${modelRows.length} 款模型`
                  : `${ledger.by_day.length} 天有資料`}
            </span>
          </div>
          {tab === "harness" ? (
            harnessRows.length ? <Brk rows={harnessRows} /> : <div className="def" style={{ marginTop: 12 }}>這段期間沒有派工紀錄。</div>
          ) : tab === "model" ? (
            modelRows.length ? <Brk rows={modelRows} /> : <div className="def" style={{ marginTop: 12 }}>這段期間沒有派工模型紀錄。</div>
          ) : (
            <DayRows rows={ledger.by_day} unit="筆" />
          )}
        </>
      ) : harnessRows.length ? (
        <Brk rows={harnessRows} />
      ) : (
        <div className="def">這段期間沒有派工紀錄。</div>
      )}
      {children}
    </div>
  );
}

/** 聊天・生成帳卡片（calls 表） */
export function CallsLedgerCard({
  costs,
  axis,
  interactive = false,
  rangeLabel,
  children,
}: {
  costs: Costs | null;
  axis: string[];
  interactive?: boolean;
  rangeLabel?: string;
  children?: ReactNode;
}) {
  const [tab, setTab] = useState<CallsTab>("modality");
  const [modFilter, setModFilter] = useState<string>("all");

  if (!costs) {
    return (
      <div className="ledger">
        <div className="lh">
          <h3>聊天・生成帳</h3>
          <span className="src">costs</span>
        </div>
        <div className="def">費用資料尚未載入（/api/costs 沒有回應）。</div>
      </div>
    );
  }

  const modalityRows: BrkRow[] = (costs.by_modality ?? []).map((m) => ({
    key: m.modality,
    label: m.label || MOD_LABELS[m.modality] || m.modality,
    value: m.cost,
    n: m.n,
    unit: "次",
    estimated: m.cost_estimated,
    onClick: interactive
      ? () => {
          setModFilter(m.modality);
          setTab("model");
        }
      : undefined,
  }));

  const allModelRows: BrkRow[] = costs.by_model
    .map((m) => ({
      key: m.model,
      label: m.model === "?" ? "?（未標模型）" : m.model,
      value: m.cost,
      n: m.n,
      unit: "次",
      estimated: m.cost_estimated,
    }))
    .sort((a, b) => (b.value ?? 0) - (a.value ?? 0) || b.n - a.n);

  const filteredModelRows: BrkRow[] =
    modFilter === "all" || !costs.by_modality_model
      ? allModelRows
      : costs.by_modality_model
          .filter((m) => m.modality === modFilter)
          .map((m) => ({
            key: `${m.modality}:${m.model}`,
            label: m.model === "?" ? "?（未標模型）" : m.model,
            value: m.cost,
            n: m.n,
            unit: "次",
            estimated: m.cost_estimated,
          }))
          .sort((a, b) => (b.value ?? 0) - (a.value ?? 0) || b.n - a.n);

  const sortedDays = [...costs.by_day].sort((a, b) => (a.day < b.day ? 1 : -1));
  const has = new Set(costs.by_day.map((d) => d.day));
  const dataDays = costs.by_day.length;
  const modChips = costs.by_modality ?? [];

  return (
    <div className="ledger">
      <div className="lh">
        <h3>聊天・生成帳</h3>
        <span className="src">costs · {rangeLabel ?? `${costs.days} 天`}</span>
      </div>
      <div className="def">依模態拆算：文字聊天與單次問答、生圖、語音、音樂、逐字稿與短片</div>
      <div className="total">
        {money(costs.total.cost)}
        <EstMark x={costs.total} sum />
        <span className="tn">
          <span className="n">{costs.total.n}</span> 次呼叫
          <br />
          <span className="n">{dataDays}</span> 天有資料
        </span>
      </div>
      <DayStrip axis={axis} has={has} rangeLabel={rangeLabel} />
      {interactive ? (
        <>
          <div className="ledger-tabs">
            <div className="sim" role="group" aria-label="聊天生成帳分類視角">
              <button type="button" aria-pressed={tab === "modality"} onClick={() => setTab("modality")}>
                依模態
              </button>
              <button type="button" aria-pressed={tab === "model"} onClick={() => setTab("model")}>
                依模型
              </button>
              <button type="button" aria-pressed={tab === "day"} onClick={() => setTab("day")}>
                依日期
              </button>
            </div>
            <span className="ledger-subcnt">
              {tab === "modality"
                ? `${modalityRows.length} 種模態（點列看模型明細）`
                : tab === "model"
                  ? `${filteredModelRows.length} 款模型`
                  : `${sortedDays.length} 天有資料`}
            </span>
          </div>
          {tab === "modality" ? (
            modalityRows.length ? (
              <Brk rows={modalityRows} />
            ) : allModelRows.length ? (
              <Brk rows={allModelRows} />
            ) : (
              <div className="def" style={{ marginTop: 12 }}>這段期間沒有呼叫紀錄。</div>
            )
          ) : tab === "model" ? (
            <>
              {modChips.length > 1 ? (
                <div className="ledger-modchips" role="group" aria-label="篩選模態">
                  <button type="button" aria-pressed={modFilter === "all"} onClick={() => setModFilter("all")}>
                    全部
                  </button>
                  {modChips.map((mc) => (
                    <button key={mc.modality} type="button" aria-pressed={modFilter === mc.modality} onClick={() => setModFilter(mc.modality)}>
                      {mc.label || MOD_LABELS[mc.modality] || mc.modality}
                    </button>
                  ))}
                </div>
              ) : null}
              {filteredModelRows.length ? (
                <Brk rows={filteredModelRows} />
              ) : (
                <div className="def" style={{ marginTop: 12 }}>這個模態在此期間沒有呼叫紀錄。</div>
              )}
            </>
          ) : (
            <DayRows rows={sortedDays} unit="次" />
          )}
        </>
      ) : modalityRows.length ? (
        <Brk rows={modalityRows} />
      ) : allModelRows.length ? (
        <Brk rows={allModelRows} />
      ) : (
        <div className="def">這段期間沒有呼叫紀錄。</div>
      )}
      {children}
    </div>
  );
}

/** 派工帳資料：daemon 有給 costs.runs 就用；沒有就拿 store 的 runs 自己算（同一形狀） */
export function useRunsLedger(costs: Costs | null, days: number): { ledger: RunsLedger; estimated: boolean; sampleN: number } {
  const history = useBoard(selectHistory);
  return useMemo(() => {
    if (costs?.runs) return { ledger: costs.runs, estimated: false, sampleN: 0 };
    return { ledger: computeRunsLedger(history, days), estimated: true, sampleN: history.length };
  }, [costs, days, history]);
}

export const FOOT_NOTE =
  "派工帳＝每派一次工，由執行的 Agent 回報的總費用（Codex 不回報費用，標示為「未回報」而非 0）。聊天・生成帳＝每呼叫一次模型 API 記一筆（聊天、單次文字生成，以及生圖、語音、音樂、轉錄與短片）。兩本帳來源與口徑不同，不可直接相加。";

/* ---------------- 看板側欄 ---------------- */

export default function Ledgers() {
  const costs = useBoard((s) => s.costs);
  const days = costs?.days ?? 30;
  const { ledger, estimated, sampleN } = useRunsLedger(costs, days);
  const axis = useMemo(() => dayAxis(today(), days), [days]);
  return (
    <aside className="costs" aria-label="費用">
      <div className="sechead">
        <h2>
          <span className="ovp" data-t="Ledger">
            Ledger
          </span>
        </h2>
        <span className="zh">費用帳冊</span>
      </div>
      <RunsLedgerCard ledger={ledger} axis={axis} estimated={estimated} sampleN={sampleN} />
      <div className="split">口徑不同　分開列計</div>
      <CallsLedgerCard costs={costs} axis={axis} />
      <p className="foot-note">{FOOT_NOTE}</p>
    </aside>
  );
}
