import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import type { Run } from "@/api/types";
import SidebarToggle from "@/components/SidebarToggle";
import { dt, harnessName, shortCwd, splitTitle, stateLabel, usd } from "@/lib/format";
import { cleanModelName } from "@/lib/modelDisplay";
import { isLiveRun, selectHistory, useBoard, type NowLine } from "@/store/board";

/* 派工工作台左欄：與 ChatList 100% 同骨架與紙墨氣質（D94）。
   頂部「＋ 新派工」＋側欄收合鈕（Ctrl+B）＋即時搜尋與狀態快篩；
   跑完的歷史工單一律回歸純淨紙墨並標上短專案資料夾籤，唯有「執行中」點亮主題專屬動態指示器。 */

type RunFilter = "all" | "live" | "error";

export interface DispatchListProps {
  activeId: string | null;
  composing: boolean;
  error?: string | null;
}

export default function DispatchList({ activeId, composing, error }: DispatchListProps) {
  const ready = useBoard((s) => s.ready);
  const runs = useBoard(selectHistory);
  const nowMap = useBoard((s) => s.now);
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<RunFilter>("all");

  const errCount = useMemo(() => runs.filter((r) => r.state === "error" || r.state === "dead").length, [runs]);

  const { liveRuns, historyRuns } = useMemo(() => {
    const q = query.trim().toLowerCase();
    const live: Run[] = [];
    const hist: Run[] = [];
    for (const r of runs) {
      const liveNow = isLiveRun(r);
      if (filter === "live" && !liveNow) continue;
      if (filter === "error" && r.state !== "error" && r.state !== "dead") continue;
      if (q) {
        const hay = `${r.title ?? ""} ${r.prompt ?? ""} ${r.model ?? ""} ${r.model ? cleanModelName(null, r.model) : ""} ${r.harness ?? ""} ${harnessName(r.harness)} ${r.cwd ?? ""} ${r.id}`.toLowerCase();
        if (!hay.includes(q)) continue;
      }
      if (liveNow) live.push(r);
      else hist.push(r);
    }
    return { liveRuns: live, historyRuns: hist };
  }, [runs, query, filter]);

  const totalLive = useMemo(() => runs.filter((r) => isLiveRun(r)).length, [runs]);
  const emptyFiltered = ready && runs.length > 0 && liveRuns.length === 0 && historyRuns.length === 0;

  return (
    <aside className="dw-side" aria-label="派工工單清單">
      <div className="sechead dw-sechead">
        <h2>
          <span className="ovp" data-t="Dispatch">
            Dispatch
          </span>
        </h2>
        <span className="zh">派工</span>
        <div className="side-head-acts">
          <Link className="dw-new" to="/dispatch?new=1" aria-current={composing ? "page" : undefined}>
            ＋ 新派工
          </Link>
          <SidebarToggle />
        </div>
      </div>

      <div className="dw-filter">
        <input
          type="search"
          className="dp-in dw-search"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="搜尋工單、資料夾、模型…"
          aria-label="搜尋派工工單"
        />
        {runs.length > 0 ? (
          <div className="dw-ftabs" role="group" aria-label="工單狀態篩選">
            <button type="button" aria-pressed={filter === "all"} onClick={() => setFilter("all")}>
              全部 <span className="n">{runs.length}</span>
            </button>
            <button type="button" aria-pressed={filter === "live"} onClick={() => setFilter("live")}>
              執行中 <span className="n">{totalLive}</span>
            </button>
            {errCount > 0 ? (
              <button type="button" aria-pressed={filter === "error"} onClick={() => setFilter("error")}>
                異常 <span className="n">{errCount}</span>
              </button>
            ) : null}
          </div>
        ) : null}
      </div>

      <div className="dw-list" role="list">
        {error ? (
          <div className="warn">
            <b>尚未連上本機服務</b>：{error}
          </div>
        ) : null}
        {!ready && !error ? <div className="feed-empty">載入工單中…</div> : null}

        {ready && runs.length === 0 ? (
          <div className="dw-list-empty">
            <p>還沒有派工紀錄。</p>
            <p>在右側選好工作資料夾與模型、交代任務即可發車；外部 Agent 透過 MCP 派出的工單也會即時同步到這裡。</p>
          </div>
        ) : null}

        {emptyFiltered ? (
          <div className="dw-list-empty">
            <p>找不到符合條件的工單。</p>
            <button
              type="button"
              className="dp-mini"
              onClick={() => {
                setQuery("");
                setFilter("all");
              }}
            >
              清除篩選
            </button>
          </div>
        ) : null}

        {liveRuns.length > 0 ? (
          <>
            <div className="dw-sec">
              <span>執行中</span>
              <span className="n">{liveRuns.length}</span>
            </div>
            {liveRuns.map((r) => (
              <DispatchItem key={r.id} run={r} active={!composing && r.id === activeId} live now={nowMap[r.id]} />
            ))}
          </>
        ) : null}

        {historyRuns.length > 0 ? (
          <>
            <div className="dw-sec">
              <span>歷史工單</span>
              <span className="n">{historyRuns.length}</span>
            </div>
            {historyRuns.map((r) => (
              <DispatchItem key={r.id} run={r} active={!composing && r.id === activeId} live={false} />
            ))}
          </>
        ) : null}
      </div>
    </aside>
  );
}

function DispatchItem({ run, active, live, now }: { run: Run; active: boolean; live: boolean; now?: NowLine }) {
  const st = splitTitle(run.title);
  const displayTitle = st.t || run.prompt?.slice(0, 40) || "（未命名工單）";
  const modelTitle = run.model ? cleanModelName(null, run.model) : "—";
  const isErr = run.state === "error" || run.state === "dead";
  const isCancelled = run.state === "cancelled";
  const proj = shortCwd(run.cwd);

  return (
    <Link
      role="listitem"
      className={`dw-item${live ? " is-live" : ""}${isErr ? " is-err" : ""}`}
      to={`/runs/${encodeURIComponent(run.id)}`}
      aria-current={active ? "page" : undefined}
    >
      <span className="dw-item-row">
        {live ? <span className="drum" aria-hidden="true" /> : null}
        {st.n > 0 ? (
          <span className="resu" title={`接續第 ${st.n} 次追問`}>
            續{st.n > 1 ? `×${st.n}` : ""}
          </span>
        ) : null}
        <span className="dw-item-title" title={displayTitle}>
          {displayTitle}
        </span>
        {live ? (
          <span className="dw-badge on">執行中</span>
        ) : isErr ? (
          <span className="dw-badge err">{stateLabel(run.state)}</span>
        ) : isCancelled ? (
          <span className="dw-badge">已取消</span>
        ) : null}
      </span>
      <span className="dw-item-meta" title={`${harnessName(run.harness)} · ${run.model ?? "—"} · ${run.cwd ?? "—"}`}>
        {proj ? <span className="dw-proj code">{proj}</span> : null}
        <span className="dw-item-model">
          {harnessName(run.harness)} · {modelTitle}
        </span>
        <span className="dw-item-r">
          <span className="n">{dt(run.started_at)}</span>
          {run.cost_usd == null ? <span className="na">—</span> : <span className="n">{usd(run.cost_usd, 4)}</span>}
        </span>
      </span>
      {live && now?.text ? (
        <span className="dw-item-now" title={now.code ? `${now.text} · ${now.code}` : now.text}>
          {now.text}
        </span>
      ) : null}
    </Link>
  );
}
