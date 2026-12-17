/* 全站唯一雙層模型名片、★ 最愛釘選鈕與旁路供應商通道切換小籤。
   主標題：乾淨的人類可讀名稱（自動剝除重複品牌前綴與美化連字號代號）＋ AA／帕雷托徽章＋狀態標章。
   副標題：全站統一「通道 · 實際代號」（代號掛 .code 不截斷）＋ 選配補充指標。
   旁路通道切換：僅在同款模型同時具備 2 家以上可用供應商時出現；選單掛載於 document.body 避免被捲動清單裁切。 */
import { useEffect, useLayoutEffect, useRef, useState, type MouseEvent, type ReactNode } from "react";
import { createPortal } from "react-dom";
import type { AAMetrics, RankBadgeInfo } from "@/api/types";
import { channelLabel, cleanModelName } from "@/lib/modelDisplay";
import { RankBadge } from "@/components/ModelFilterBar";

export interface CardModel {
  id: string;
  canonical_id?: string;
  provider: string;
  name?: string;
  rank_badge?: RankBadgeInfo;
  aa_metrics?: AAMetrics | null;
}

export function ModelCard({
  model,
  providerLabels,
  badges,
  extraSub,
  showRank = true,
  hideChannel = false,
  className,
}: {
  model: CardModel;
  providerLabels?: Record<string, { label?: string } | undefined>;
  badges?: ReactNode;
  extraSub?: ReactNode;
  showRank?: boolean;
  hideChannel?: boolean;
  className?: string;
}) {
  const title = cleanModelName(model.name, model.id);
  const chan = channelLabel(model.provider, providerLabels);
  return (
    <span className={`mc-card${className ? ` ${className}` : ""}`}>
      <span className="mc-title">
        <span className="mc-name">{title}</span>
        {showRank ? <RankBadge m={model} /> : null}
        {badges}
      </span>
      <span className="mc-sub">
        {!hideChannel ? (
          <>
            <span className="mc-chan">{chan}</span>
            <span className="mc-dot" aria-hidden="true">
              ·
            </span>
          </>
        ) : null}
        <span className="code">{model.id}</span>
        {extraSub}
      </span>
    </span>
  );
}

/** 列左側 ★ / ☆ 釘選按鈕（不觸發外層整列選中） */
export function FavoriteStar({
  active,
  modelName,
  onToggle,
  disabled,
}: {
  active: boolean;
  modelName: string;
  onToggle: () => void;
  disabled?: boolean;
}) {
  const handleClick = (e: MouseEvent) => {
    e.stopPropagation();
    e.preventDefault();
    if (!disabled) onToggle();
  };
  return (
    <button
      type="button"
      className={`mc-star${active ? " on" : ""}`}
      aria-pressed={active}
      aria-label={active ? `取消釘選最愛：${modelName}` : `釘選為最愛：${modelName}`}
      title={active ? "取消最愛（跨視窗同步）" : "釘選最愛（跨視窗同步）"}
      disabled={disabled}
      onClick={handleClick}
    >
      {active ? "★" : "☆"}
    </button>
  );
}

/** 旁路供應商切換小籤：僅於該模型同時具備 ≥2 家可用供應商時顯示 */
export function ChannelSwitch<M extends CardModel>({
  channels,
  current,
  providerLabels,
  priceOf,
  onPick,
  disabled,
  compact = false,
}: {
  channels: M[];
  current: M;
  providerLabels?: Record<string, { label?: string } | undefined>;
  priceOf?: (m: M) => string | null;
  onPick: (m: M) => void;
  disabled?: boolean;
  compact?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const btnRef = useRef<HTMLButtonElement>(null);
  const popRef = useRef<HTMLDivElement>(null);
  const [pos, setPos] = useState<{ top: number; left: number; up: boolean } | null>(null);

  useLayoutEffect(() => {
    if (!open || !btnRef.current) return;
    const place = () => {
      const btn = btnRef.current;
      if (!btn) return;
      const r = btn.getBoundingClientRect();
      const popW = Math.max(236, popRef.current?.offsetWidth ?? 248);
      const popH = popRef.current?.offsetHeight ?? Math.min(240, channels.length * 48 + 12);
      const spaceBelow = window.innerHeight - r.bottom - 10;
      const up = spaceBelow < popH && r.top > spaceBelow;
      const left = Math.max(8, Math.min(r.right - popW, window.innerWidth - popW - 8));
      const top = up ? Math.max(8, r.top - popH - 4) : Math.min(window.innerHeight - popH - 8, r.bottom + 4);
      setPos({ top, left, up });
    };
    place();
    window.addEventListener("scroll", place, true);
    window.addEventListener("resize", place);
    return () => {
      window.removeEventListener("scroll", place, true);
      window.removeEventListener("resize", place);
    };
  }, [open, channels.length]);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: globalThis.MouseEvent) => {
      const t = e.target as Node;
      if (btnRef.current?.contains(t) || popRef.current?.contains(t)) return;
      setOpen(false);
    };
    const onKey = (e: globalThis.KeyboardEvent) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        setOpen(false);
      }
    };
    document.addEventListener("mousedown", onDown, true);
    document.addEventListener("keydown", onKey, true);
    return () => {
      document.removeEventListener("mousedown", onDown, true);
      document.removeEventListener("keydown", onKey, true);
    };
  }, [open]);

  if (channels.length < 2) return null;

  const curLabel = channelLabel(current.provider, providerLabels);
  return (
    <span className="mc-chanwrap">
      <button
        ref={btnRef}
        type="button"
        className={`mc-chanbtn${compact ? " compact" : ""}`}
        aria-expanded={open}
        aria-haspopup="listbox"
        disabled={disabled}
        title="切換這支模型的供應商通道"
        onClick={(e) => {
          e.stopPropagation();
          e.preventDefault();
          if (!disabled) setOpen((v) => !v);
        }}
      >
        <span>{curLabel}</span>
        <span className="mc-car" aria-hidden="true">
          ▾
        </span>
      </button>
      {open &&
        createPortal(
          <div
            ref={popRef}
            className="mc-chanpop"
            role="listbox"
            aria-label="選擇供應商通道"
            style={pos ? { top: `${pos.top}px`, left: `${pos.left}px` } : { visibility: "hidden", top: 0, left: 0 }}
            onMouseDown={(e) => e.stopPropagation()}
            onClick={(e) => e.stopPropagation()}
          >
            {channels.map((ch) => {
              const isCur = ch.id === current.id && ch.provider === current.provider;
              const pr = priceOf?.(ch) ?? null;
              return (
                <button
                  key={`${ch.provider}/${ch.id}`}
                  type="button"
                  role="option"
                  aria-selected={isCur}
                  className={`mc-chanopt${isCur ? " on" : ""}`}
                  onClick={(e) => {
                    e.stopPropagation();
                    setOpen(false);
                    onPick(ch);
                  }}
                >
                  <span className="mc-chanopt-l">
                    <span className="mc-chanopt-t">
                      {isCur ? "✓ " : ""}
                      {channelLabel(ch.provider, providerLabels)}
                    </span>
                    <span className="code">{ch.id}</span>
                  </span>
                  {pr ? <span className="mc-chanopt-p n">{pr}</span> : null}
                </button>
              );
            })}
          </div>,
          document.body,
        )}
    </span>
  );
}
