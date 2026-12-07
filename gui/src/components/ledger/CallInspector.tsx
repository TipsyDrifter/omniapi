import { useDeferredValue, useEffect, useState } from "react";
import { api } from "@/api/client";
import type { CallRow } from "@/api/types";
import { EstMark } from "@/components/EstMark";
import { GEN_TOOLS, sourceZh } from "@/components/works/wall";
import { dt, usd } from "@/lib/format";
import { useBoard } from "@/store/board";
import CallDrawer, { ALL_TOOL_ZH, CALL_STATUS_ZH } from "./CallDrawer";

type Scope = "all" | "text" | "gen" | "chat";

const SCOPES: { k: Scope; zh: string }[] = [
  { k: "all", zh: "全部" },
  { k: "text", zh: "文字呼叫" },
  { k: "gen", zh: "生成工具" },
  { k: "chat", zh: "聊天" },
];

const PAGE_SIZE = 30;

function toolsForScope(scope: Scope): string[] | undefined {
  if (scope === "text") return ["complete_text"];
  if (scope === "gen") return GEN_TOOLS;
  if (scope === "chat") return ["chat"];
  return undefined;
}

export default function CallInspector() {
  const costs = useBoard((s) => s.costs);
  const [scope, setScope] = useState<Scope>("all");
  const [onlyErr, setOnlyErr] = useState(false);
  const [q, setQ] = useState("");
  const dq = useDeferredValue(q.trim());
  const [rows, setRows] = useState<CallRow[] | null>(null);
  const [hasMore, setHasMore] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    api
      .calls({
        tool: toolsForScope(scope),
        status: onlyErr ? "error,unsettled" : undefined,
        q: dq || undefined,
        limit: PAGE_SIZE,
        compact: true,
      })
      .then((list) => {
        if (!alive) return;
        setRows(list);
        setHasMore(list.length >= PAGE_SIZE);
        setErr(null);
      })
      .catch((e: unknown) => {
        if (alive) setErr(e instanceof Error ? e.message : String(e));
      });
    return () => {
      alive = false;
    };
  }, [scope, onlyErr, dq, costs]);

  const loadMore = () => {
    if (!rows?.length || loadingMore) return;
    const lastTs = rows[rows.length - 1].ts;
    setLoadingMore(true);
    api
      .calls({
        tool: toolsForScope(scope),
        status: onlyErr ? "error,unsettled" : undefined,
        q: dq || undefined,
        before: lastTs,
        limit: PAGE_SIZE,
        compact: true,
      })
      .then((more) => {
        setRows((prev) => {
          const base = prev ?? [];
          const seen = new Set(base.map((x) => x.id));
          return [...base, ...more.filter((x) => !seen.has(x.id))];
        });
        setHasMore(more.length >= PAGE_SIZE);
      })
      .catch((e: unknown) => setErr(e instanceof Error ? e.message : String(e)))
      .finally(() => setLoadingMore(false));
  };

  return (
    <section className="ledger ci-box" aria-label="呼叫紀錄檢視器">
      <div className="lh">
        <h3>呼叫紀錄</h3>
        <span className="src">
          calls · {rows ? <span className="n">{rows.length}</span> : "—"} 筆
        </span>
      </div>
      <div className="def">
        點任一筆展開看完整提問、系統指令、回覆內容與花費；單次文字呼叫可直接一鍵帶進聊天室接著問。
      </div>

      <div className="ci-bar">
        <div className="sim" role="group" aria-label="工具分類">
          {SCOPES.map((s) => (
            <button key={s.k} type="button" aria-pressed={scope === s.k} onClick={() => setScope(s.k)}>
              {s.zh}
            </button>
          ))}
        </div>
        <button type="button" className="ci-toggle" aria-pressed={onlyErr} onClick={() => setOnlyErr((v) => !v)}>
          只看失敗
        </button>
        <label className="ci-q">
          <span>搜</span>
          <input
            type="search"
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder="模型、提示詞或回覆關鍵字"
            aria-label="搜尋呼叫紀錄"
          />
        </label>
      </div>

      {err ? (
        <div className="warn">
          <b>讀不到呼叫紀錄</b>：{err}
        </div>
      ) : !rows ? (
        <div className="def">正在讀取呼叫紀錄…</div>
      ) : !rows.length ? (
        <div className="def">目前篩選條件下沒有呼叫紀錄。</div>
      ) : (
        <>
          <ul className="ci-list">
            {rows.map((c) => {
              const ids = c.artifact_ids ?? [];
              const snippet = c.preview_prompt || c.preview_reply || c.error || null;
              return (
                <li key={c.id}>
                  <button
                    type="button"
                    className={`ci-row${selectedId === c.id ? " is-sel" : ""}${c.status === "unsettled" ? " unsettled" : ""}`}
                    onClick={() => setSelectedId(c.id)}
                  >
                    <span className="n ci-t">{dt(c.ts)}</span>
                    <span className="ci-tool">
                      <b>{ALL_TOOL_ZH[c.tool] ?? c.tool}</b>
                      <small>{sourceZh(c.source)}</small>
                    </span>
                    <span className="ci-main">
                      <span className="ci-mline">
                        <span className="code ci-m">{c.model ?? "—"}</span>
                        {c.has_system ? <span className="ci-flag">System</span> : null}
                        {c.has_reasoning ? <span className="ci-flag">思考</span> : null}
                        {c.has_messages ? <span className="ci-flag">多輪</span> : null}
                      </span>
                      {snippet ? <span className="ci-prev">{snippet}</span> : null}
                    </span>
                    <span className="n ci-c">
                      {c.cost_usd != null ? (
                        <>
                          {usd(c.cost_usd)}
                          <EstMark x={c} />
                        </>
                      ) : (
                        <span className="nil">
                          {c.status === "unsettled" ? "費用不明" : c.status === "running" || c.status === "started" ? "進行中" : "未回報"}
                        </span>
                      )}
                    </span>
                    <span className={`rg-s${c.status === "ok" ? "" : " bad"}`}>{CALL_STATUS_ZH[c.status] ?? c.status}</span>
                    <span className="ci-go">{ids.length ? (ids.length > 1 ? `作品 ${ids.length} →` : "作品 →") : "展開 →"}</span>
                  </button>
                </li>
              );
            })}
          </ul>
          {hasMore ? (
            <div className="ci-more">
              <button type="button" className="btn" disabled={loadingMore} onClick={loadMore}>
                {loadingMore ? "載入中…" : "載入更早紀錄"}
              </button>
            </div>
          ) : null}
        </>
      )}

      <CallDrawer callId={selectedId} onClose={() => setSelectedId(null)} />
    </section>
  );
}
