import { useCallback, useRef, useState, type CSSProperties, type KeyboardEvent, type PointerEvent as ReactPointerEvent } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import NoProviderNotice from "@/components/NoProviderNotice";
import PassBanner from "@/components/PassBanner";
import { useSidebarShortcut } from "@/components/SidebarToggle";
import { DispatchCompose, DispatchDetail, DispatchList } from "@/components/dispatch";
import { useTier } from "@/lib/rwd";
import { isLiveRun, selectRun, useBoard } from "@/store/board";
import {
  clampDispatchSideWidth,
  DEFAULT_DISPATCH_SIDE_WIDTH,
  MAX_DISPATCH_SIDE_WIDTH,
  MIN_DISPATCH_SIDE_WIDTH,
  readDispatchSideWidth,
  saveDispatchSideWidth,
  useSideCollapsed,
} from "@/themes";

/* 派工工作台（`/dispatch` 與 `/runs/:id`）：與聊天頁 100% 同版面骨架（D94）。
   左欄：＋ 新派工、側欄收合鈕（Ctrl+B）、搜尋篩選、執行中工單、歷史工單（支援拖曳調寬與一鍵收合）。
   右欄：原地發起新派工對話框，或置中展開紙底高密度工單聯、完整活動流與底部接續追問輸入框。
   手機（S 段）：清單與詳情／新派工拆成兩層（.dw-page.is-detail + .ctxbar 返回列）。 */
export default function DispatchPage() {
  useSidebarShortcut();
  const tier = useTier();
  const [collapsed] = useSideCollapsed();
  const sideHidden = collapsed && tier !== "s";

  const { id } = useParams();
  const [params] = useSearchParams();
  const ready = useBoard((s) => s.ready);
  const error = useBoard((s) => s.error);
  const firstLiveId = useBoard((s) => s.order.find((rid) => isLiveRun(s.runs[rid])) ?? null);
  const firstRunId = useBoard((s) => s.order[0] ?? null);

  const [sideW, setSideW] = useState<number>(() => readDispatchSideWidth());
  const [dragging, setDragging] = useState(false);
  const secRef = useRef<HTMLElement>(null);

  const onResizeStart = useCallback(
    (e: ReactPointerEvent<HTMLDivElement>) => {
      if (e.button !== 0) return;
      e.preventDefault();
      const startX = e.clientX;
      const startW = sideW;
      setDragging(true);
      let latest = startW;
      const onMove = (ev: PointerEvent) => {
        const containerW = secRef.current?.clientWidth ?? window.innerWidth;
        const maxAllowed = Math.min(MAX_DISPATCH_SIDE_WIDTH, Math.max(MIN_DISPATCH_SIDE_WIDTH, containerW - 420));
        latest = Math.round(Math.min(maxAllowed, Math.max(MIN_DISPATCH_SIDE_WIDTH, startW + (ev.clientX - startX))));
        setSideW(latest);
      };
      const onUp = () => {
        setDragging(false);
        saveDispatchSideWidth(latest);
        window.removeEventListener("pointermove", onMove);
        window.removeEventListener("pointerup", onUp);
        window.removeEventListener("pointercancel", onUp);
      };
      window.addEventListener("pointermove", onMove);
      window.addEventListener("pointerup", onUp);
      window.addEventListener("pointercancel", onUp);
    },
    [sideW],
  );

  const onResizerKey = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
      e.preventDefault();
      const next = clampDispatchSideWidth(sideW + (e.key === "ArrowRight" ? 16 : -16));
      setSideW(next);
      saveDispatchSideWidth(next);
    } else if (e.key === "Home") {
      e.preventDefault();
      const next = saveDispatchSideWidth(DEFAULT_DISPATCH_SIDE_WIDTH);
      setSideW(next);
    }
  };

  const resetWidth = () => {
    const next = saveDispatchSideWidth(DEFAULT_DISPATCH_SIDE_WIDTH);
    setSideW(next);
  };

  const wantNew = !id && (params.has("new") || params.has("compose") || params.has("cwd") || params.has("model") || params.has("prompt"));
  const fallbackRunId = !id && !wantNew ? firstLiveId ?? firstRunId : null;
  const activeRunId = id ?? fallbackRunId;
  const composing = wantNew || (!activeRunId && ready);

  const activeRun = useBoard(selectRun(activeRunId));
  const mobileDetail = !!id || wantNew;
  const ctxTitle = wantNew ? "新派工" : activeRun?.title?.replace(/^↩+\s*/, "") || "派工詳情";

  const style = { "--dw-side-w": `${sideW}px` } as CSSProperties;

  return (
    <section
      ref={secRef}
      className={`dw-page wrap${mobileDetail ? " is-detail" : ""}${sideHidden ? " is-collapsed" : ""}${dragging ? " is-resizing" : ""}`}
      style={style}
    >
      <DispatchList activeId={activeRunId} composing={composing} error={error} />

      <div
        className="dw-resizer"
        role="separator"
        aria-orientation="vertical"
        aria-label="拖曳調整工單清單寬度（雙擊還原預設）"
        aria-valuenow={sideW}
        aria-valuemin={MIN_DISPATCH_SIDE_WIDTH}
        aria-valuemax={MAX_DISPATCH_SIDE_WIDTH}
        tabIndex={0}
        title="拖曳調整左欄寬度 · 雙擊還原預設"
        onPointerDown={onResizeStart}
        onDoubleClick={resetWidth}
        onKeyDown={onResizerKey}
      />

      <div className="dw-main">
        <div className="ctxbar">
          <Link className="back" to="/dispatch">
            ‹ 派工
          </Link>
          <span className="t">{ctxTitle}</span>
        </div>

        <PassBanner compact />
        {error ? (
          <div className="warn dw-banner" role="alert">
            <b>尚未連上本機服務</b>：{error}。請確認桌面版或背景服務（<span className="code">omni serve</span>）正在運行，連上後會自動接續。
          </div>
        ) : null}
        <NoProviderNotice compact />

        {composing ? (
          <DispatchCompose />
        ) : activeRunId ? (
          <DispatchDetail key={activeRunId} runId={activeRunId} />
        ) : (
          <div className="dw-detail-empty">
            <div className="feed-empty">載入派工工作台中…</div>
          </div>
        )}
      </div>
    </section>
  );
}
