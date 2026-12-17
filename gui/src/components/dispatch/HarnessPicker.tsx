import { useEffect, useRef, useState } from "react";
import type { Harness, HarnessesResponse, ModelEntry } from "@/api/types";
import { harnessClass, harnessName } from "@/lib/format";
import { installExternalTool, useSettings } from "@/store/settings";
import { CLAUDE_DIRECT_PROVIDERS, effectiveAutoHarness, harnessBlock, type HarnessSel } from "./draft";

/**
 * 精簡單行派工執行器列（放在模型區下方，與模型名片「旁路通道切換」同等級）：
 * - 供應商與計費來源 100% 由模型名片決定；執行器絕不暗自改換供應商或偷改扣 OpenRouter 的錢。
 * - 僅當同廠同把 Key 具備 2 條合法可用執行器（Qwen 直連 / Moonshot 直連，且原廠 CLI 與 Claude Code 皆可用）時，
 *   引擎名才變成可點擊的輕量下拉切換小籤（如 `Qwen Code ▾`）。
 * - 缺原生 CLI 時原地提供一鍵代裝；若有可用 OpenRouter 同款模型，提供顯式「改用經 OpenRouter 通道」按鈕讓帳單完全透明。
 * - 開發用 `replay`（重播）僅在 `OMNIAPI_DEV=1`（`hs?.replay` 存在）時於該列角落輕量呈現。
 */
export function HarnessPicker(props: {
  hs: HarnessesResponse | null;
  error: string | null;
  sel: HarnessSel;
  onSel: (h: HarnessSel) => void;
  /** 模型原廠對應的原生 harness（未經兜底前） */
  nativeAuto: string | null;
  /** 目前選用模型的供應商 */
  provider: string | null;
  /** 若目前為直連模型且存在可用的 OpenRouter 同款模型，提供顯式切通道按鈕 */
  openrouterTwin?: ModelEntry | null;
  onSwitchModel?: (m: ModelEntry) => void;
  replayId: string;
  onReplayId: (v: string) => void;
}) {
  const { hs, error, sel, onSel, nativeAuto, provider, openrouterTwin, onSwitchModel, replayId, onReplayId } = props;
  const toolJobs = useSettings((s) => s.toolJobs);
  const [menuOpen, setMenuOpen] = useState(false);
  const popRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!menuOpen) return;
    const onDown = (e: MouseEvent) => {
      if (popRef.current && !popRef.current.contains(e.target as Node)) setMenuOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setMenuOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [menuOpen]);

  const isReplay = sel === "replay";
  const resolvedAuto = effectiveAutoHarness(nativeAuto, hs);
  const effectiveAuto = resolvedAuto.harness;
  const fallbackFrom = resolvedAuto.fallbackFrom;

  // 同廠同把 Key 雙可用（僅 Qwen 直連 / Moonshot 直連：原生 CLI + 原廠相容 Claude Code 皆就緒）
  const directClaude = !!(provider && CLAUDE_DIRECT_PROVIDERS.has(provider));
  const dualEligible = !isReplay && !!nativeAuto && nativeAuto !== "claude" && directClaude;
  const nativeReady = !!(nativeAuto && !harnessBlock(nativeAuto, hs));
  const claudeReady = !harnessBlock("claude", hs);
  const canSwitchEngine = dualEligible && nativeReady && claudeReady;

  const activeHarness = isReplay ? "replay" : sel === "auto" ? effectiveAuto : sel;
  const activeBlock = isReplay ? null : harnessBlock(activeHarness, hs);
  const activeViaPass = !!(activeHarness && activeHarness !== "replay" && hs?.[activeHarness]?.via_pass);

  const nativeInfo = nativeAuto && hs ? hs[nativeAuto] : null;
  const nativeToolId = nativeInfo?.tool_id ?? null;
  const nativeMissingCli = !!(nativeAuto && nativeInfo && nativeInfo.cli === false && nativeToolId);
  const installJob = nativeToolId ? toolJobs[nativeToolId] : undefined;
  const installing = installJob?.state === "running";

  const switchOptions: { value: HarnessSel; harness: Harness; label: string; sub: string }[] = canSwitchEngine && nativeAuto
    ? [
        { value: "auto", harness: nativeAuto as Harness, label: harnessName(nativeAuto), sub: "原廠特調（預設）" },
        { value: "claude", harness: "claude", label: "Claude Code", sub: "同把原廠 Key · 相容端點" },
      ]
    : [];

  return (
    <div className="dp-hbar-wrap">
      {error ? (
        <div className="warn">
          <b>讀不到執行器狀態</b>：{error}。仍可送出，能不能跑由後端判斷。
        </div>
      ) : null}

      <div className="dp-hbar" aria-label="派工執行器">
        <span className="lbl">執行器</span>
        {isReplay ? (
          <span className="dp-hbar-val">
            <span className="hm h-unknown" />
            <b>重播（開發用）</b>
            <span className="dp-hbar-sub">不呼叫模型、不計費</span>
          </span>
        ) : canSwitchEngine ? (
          <div className="dp-hdrop" ref={popRef}>
            <button
              type="button"
              className="mc-chanbtn dp-hbtn"
              aria-haspopup="listbox"
              aria-expanded={menuOpen}
              onClick={() => setMenuOpen((v) => !v)}
              title="同把原廠 Key 切換執行器"
            >
              <span className={`hm ${harnessClass(activeHarness)}`} />
              <span>{harnessName(activeHarness)}</span>
              <span aria-hidden="true">▾</span>
            </button>
            {menuOpen ? (
              <div className="dp-hpop" role="listbox" aria-label="切換同廠執行器">
                {switchOptions.map((opt) => {
                  const selected = (opt.value === "auto" && (sel === "auto" || sel === nativeAuto)) || sel === opt.value;
                  return (
                    <button
                      key={opt.harness}
                      type="button"
                      role="option"
                      aria-selected={selected}
                      className="dp-hpop-row"
                      onClick={() => {
                        onSel(opt.value);
                        setMenuOpen(false);
                      }}
                    >
                      <span className={`hm ${harnessClass(opt.harness)}`} />
                      <span className="nm">{opt.label}</span>
                      <span className="sub">{opt.sub}</span>
                    </button>
                  );
                })}
              </div>
            ) : null}
            <span className="dp-hbar-sub">
              {sel === "claude" ? "同把原廠 Key · 相容端點" : "原廠特調"}
              {activeViaPass ? " · OmniAPI Pass" : ""}
            </span>
          </div>
        ) : (
          <span className="dp-hbar-val">
            <span className={`hm ${harnessClass(activeHarness)}`} />
            <b>{activeHarness ? harnessName(activeHarness) : "送出時由後端判斷"}</b>
            {fallbackFrom ? <span className="dp-hbar-sub">原廠相容兜底</span> : null}
            {!fallbackFrom && activeViaPass ? <span className="dp-hbar-sub">OmniAPI Pass 閘道</span> : null}
          </span>
        )}

        <span className="dp-hbar-acts">
          {!isReplay && fallbackFrom && nativeToolId ? (
            <button
              type="button"
              className="lnk"
              disabled={installing}
              onClick={() => void installExternalTool(nativeToolId, harnessName(fallbackFrom))}
              title={`安裝 ${harnessName(fallbackFrom)} 後將自動改用原廠執行器`}
            >
              {installing ? "安裝中…" : `加裝 ${harnessName(fallbackFrom)}`}
            </button>
          ) : null}
          {hs?.replay ? (
            <button
              type="button"
              className={`dp-replay-tog${isReplay ? " on" : ""}`}
              aria-pressed={isReplay}
              onClick={() => onSel(isReplay ? "auto" : "replay")}
              title="開發測試用：重播既有工單事件，不呼叫模型"
            >
              {isReplay ? "離開重播" : "開發重播"}
            </button>
          ) : null}
        </span>
      </div>

      {!isReplay && !fallbackFrom && activeBlock ? (
        <div className="warn dp-hwarn">
          <div>
            這個模型預設走 <b>{harnessName(activeHarness)}</b>，目前{activeBlock}，送出會失敗。
            {nativeMissingCli
              ? openrouterTwin
                ? "可直接一鍵安裝，或顯式切至 OpenRouter 通道由 Claude Code 執行。"
                : "可直接一鍵安裝，或到模型清單換成其他已就緒的模型。"
              : "請先到設定補上金鑰，或換其他模型。"}
          </div>
          <div className="dp-hwarn-acts">
            {nativeMissingCli && nativeToolId ? (
              <button
                type="button"
                className="btn solid"
                disabled={installing}
                onClick={() => void installExternalTool(nativeToolId, harnessName(nativeAuto))}
              >
                {installing ? "正在安裝…" : `一鍵安裝 ${harnessName(nativeAuto)}`}
              </button>
            ) : null}
            {nativeMissingCli && openrouterTwin && onSwitchModel ? (
              <button
                type="button"
                className="btn"
                onClick={() => onSwitchModel(openrouterTwin)}
              >
                改用經 OpenRouter 通道
              </button>
            ) : null}
          </div>
        </div>
      ) : null}

      {installJob && (installJob.state === "running" || installJob.state === "error" || installJob.state === "done") ? (
        <div className={`tl-job ${installJob.state}`} role="status">
          <span>{installJob.message}</span>
        </div>
      ) : null}

      {isReplay ? (
        <div className="dp-replay">
          <label className="lbl" htmlFor="dp-replay-id">
            Source run
          </label>
          <input id="dp-replay-id" className="dp-in code" placeholder="留空＝重播最近一筆完成的 run" value={replayId} onChange={(e) => onReplayId(e.target.value)} spellCheck={false} />
          <div className="dp-note">
            送出 <span className="code">{replayId.trim() ? `replay:${replayId.trim()}` : "replay"}</span>：把舊 run 的事件重吐一次，不呼叫模型、不計費。
          </div>
        </div>
      ) : null}
    </div>
  );
}
