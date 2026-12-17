import { useCallback, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api } from "@/api/client";
import SidebarToggle from "@/components/SidebarToggle";
import EventStrip from "@/components/feed/EventStrip";
import { RunTitle, useElapsed } from "@/components/live";
import { CancelButton, ThreadView, mergeRun, useThread } from "@/components/thread";
import { dt, dur, harnessName, stateLabel, usd } from "@/lib/format";
import { cleanModelName } from "@/lib/modelDisplay";
import { isLiveRun, selectEvents, selectLiveIds, selectRun, useBoard } from "@/store/board";

/* 派工工作台右欄：與聊天頁完全同構的表頭 ＋ 置中閱讀軸頂端「高密度紙底工單聯（.job-stub）」＋ 完整步驟與追問串（D94）。
   · 不佔橫向寬度、不鋪滿刺眼螢光底色；
   · 僅執行中點亮動態指示器（孔版滾筒／霜月呼吸朱點／素箋細弧轉圈），收工後回歸純淨紙墨；
   · 三套風格各自轉換結構：孔版紙底打孔聯、霜月無框和紙尺牘題箋、素箋極簡 1px 資訊列。 */

export interface DispatchDetailProps {
  runId: string;
}

export default function DispatchDetail({ runId }: DispatchDetailProps) {
  const navigate = useNavigate();
  const { thread, error, prime } = useThread(runId);
  const [infoOpen, setInfoOpen] = useState(false);

  const liveCount = useBoard(selectLiveIds).length;
  const leafId = thread?.leaf_id ?? runId;
  const leafStore = useBoard(selectRun(leafId));
  const targetStore = useBoard(selectRun(runId));
  const leafEvents = useBoard(selectEvents(leafId));
  const leafNow = useBoard((s) => s.now[leafId]);
  const leafFromThread = thread?.runs[thread.runs.length - 1];
  const leaf = leafFromThread ? mergeRun(leafFromThread, leafStore) : leafStore ?? targetStore;

  const live = isLiveRun(leaf);
  const isErr = leaf?.state === "error" || leaf?.state === "dead";
  const elapsed = useElapsed(
    leaf ?? {
      id: runId,
      conversation_id: null,
      title: null,
      prompt: null,
      harness: "",
      model: null,
      cwd: null,
      state: "done",
      started_at: 0,
      ended_at: null,
      turns: 0,
      context_tokens: null,
      cost_usd: null,
      pid: null,
      session_id: null,
      dispatcher: null,
      result: null,
      error: null,
      meta: null,
      live: false,
    },
  );

  const onStarted = useCallback(
    async (nextRunId: string) => {
      try {
        prime(await api.thread(nextRunId));
      } catch {
        /* 換網址後 useThread 會再補抓 */
      }
      navigate(`/runs/${encodeURIComponent(nextRunId)}`, { replace: true });
    },
    [navigate, prime],
  );

  const segCount = thread?.runs.length ?? 1;
  const totalCost = thread
    ? thread.runs.reduce<number | null>((acc, r) => (r.cost_usd == null ? acc : (acc ?? 0) + r.cost_usd), null)
    : leaf?.cost_usd ?? null;
  const totalTurns = thread
    ? thread.runs.reduce((acc, r) => acc + (r.turns ?? 0), 0)
    : leaf?.turns ?? 0;

  const modelName = leaf?.model ? cleanModelName(null, leaf.model) : "—";
  const endpoint = typeof leaf?.meta?.endpoint === "string" ? leaf.meta.endpoint : null;

  const nowSummary = live
    ? leafNow?.text
      ? `${leafNow.text}${leafNow.code ? ` · ${leafNow.code}` : ""}`
      : "等待執行器回傳步驟…"
    : isErr
      ? leaf?.error || "執行中斷或發生錯誤"
      : leaf?.state === "cancelled"
        ? "已手動中止"
        : "已收工";

  const statusText = live
    ? leaf?.state === "starting"
      ? "啟動中"
      : "執行中"
    : leaf
      ? stateLabel(leaf.state)
      : "載入中";

  const jobStub = leaf ? (
    <article className={`job-stub${live ? " is-live" : ""}${isErr ? " is-err" : ""}${infoOpen ? " is-open" : ""}`} aria-label="工單摘要聯">
      <div className="js-top">
        <span className={`js-status${live ? " is-live" : ""}${isErr ? " is-err" : ""}`}>
          {live ? <span className="drum" aria-hidden="true" /> : null}
          {statusText}
        </span>

        <div className="js-meta-main">
          <b>{harnessName(leaf.harness)}</b>
          <span aria-hidden="true">·</span>
          <span>{modelName}</span>
          {leaf.cwd ? (
            <>
              <span aria-hidden="true">·</span>
              <span className="code js-cwd" title={leaf.cwd}>
                {leaf.cwd}
              </span>
            </>
          ) : null}
        </div>

        <div className="js-metrics">
          <span>
            回合<strong className="n">{totalTurns}</strong>
          </span>
          {elapsed != null ? (
            <span>
              耗時<strong className="n">{dur(elapsed)}</strong>
            </span>
          ) : null}
          <span>
            費用
            {totalCost == null ? (
              <strong className="na">未回報</strong>
            ) : (
              <strong className="n cost">{usd(totalCost, 4)}</strong>
            )}
          </span>
        </div>
      </div>

      <div className="js-perf" aria-hidden="true" />

      <div className="js-bot">
        <span className="js-now" title={nowSummary}>
          {nowSummary}
        </span>

        {leafEvents.length > 0 ? (
          <>
            <div className="js-mini-strip" title={`共 ${leafEvents.length} 則事件`}>
              <EventStrip events={leafEvents} max={80} />
            </div>
            <span className="js-ev-text">
              事件 <span className="n">{leafEvents.length}</span> 則
            </span>
          </>
        ) : null}
        <button
          type="button"
          className="js-more-s only-s"
          aria-expanded={infoOpen}
          onClick={() => setInfoOpen((o) => !o)}
        >
          {infoOpen ? "收起 ▴" : "細項 ▾"}
        </button>
      </div>

      {infoOpen ? (
        <dl className="js-drawer">
          <div>
            <dt>RUN ID</dt>
            <dd className="code">{leaf.id}</dd>
          </div>
          <div>
            <dt>MODEL ID</dt>
            <dd className="code">{leaf.model || "—"}</dd>
          </div>
          <div>
            <dt>開始</dt>
            <dd className="n">{dt(leaf.started_at)}</dd>
          </div>
          <div>
            <dt>結束</dt>
            <dd className="n">{leaf.ended_at != null ? dt(leaf.ended_at) : live ? "執行中" : "—"}</dd>
          </div>
          <div>
            <dt>SESSION</dt>
            <dd className="code">{leaf.session_id || "—"}</dd>
          </div>
          <div>
            <dt>派工來源</dt>
            <dd>{leaf.dispatcher || "—"} {endpoint ? <span className="code">({endpoint})</span> : null}</dd>
          </div>
        </dl>
      ) : null}
    </article>
  ) : null;

  return (
    <div className={`dw-detail${live ? " is-live" : ""}`}>
      <header className="ch-head dw-top-head">
        <div className="rail-bar">
          <SidebarToggle liveCount={liveCount} />
          <Link className="rail-plus" to="/dispatch?new=1" title="原地發起新派工">
            ＋ 新派工
          </Link>
        </div>

        <h1 className="ch-title static">
          {leaf ? <RunTitle title={leaf.title || leaf.prompt?.slice(0, 40) || "（未命名工單）"} /> : error ? "找不到這筆工單" : "載入工單中…"}
        </h1>

        {segCount > 1 ? (
          <span className="dw-badge">
            <span className="n">{segCount}</span> 段
          </span>
        ) : null}

        <span className="ch-acts">
          {leaf && live ? <CancelButton runId={leaf.id} /> : null}
          {leaf ? (
            <button type="button" className="ch-act" aria-expanded={infoOpen} onClick={() => setInfoOpen((o) => !o)}>
              {infoOpen ? "收起細項 ▴" : "工單細項 ▾"}
            </button>
          ) : null}
        </span>
      </header>

      {leaf?.error && !live ? (
        <div className="warn dw-head-err" role="alert">
          <b>執行中斷或錯誤</b>：{leaf.error}
        </div>
      ) : null}

      {error && !thread ? (
        <div className="dw-detail-empty">
          <div className="warn" role="alert">
            <b>讀取工單失敗</b>：<span className="code">{error}</span>
          </div>
        </div>
      ) : thread ? (
        <ThreadView key={thread.root_id} thread={thread} targetId={runId} onStarted={onStarted} topSlot={jobStub} />
      ) : (
        <div className="dw-detail-empty">
          <div className="feed-empty">載入活動流中…</div>
        </div>
      )}
    </div>
  );
}
