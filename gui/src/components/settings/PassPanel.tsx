import { useState, type KeyboardEvent } from "react";
import type { PassView } from "@/api/types";
import { activatePass, refreshPass, removePass, setPassEnabled, useSettings } from "@/store/settings";

function fmtUsd(v: number | null | undefined, digits = 4): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  return `$${v.toFixed(digits)}`;
}

function fmtDate(iso: string | null | undefined): string | null {
  if (!iso) return null;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(0, 10);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

function fmtAgo(ts: number | null | undefined): string {
  if (!ts) return "尚未同步";
  const sec = Math.max(0, Math.round(Date.now() / 1000 - ts));
  if (sec < 60) return "剛剛同步";
  if (sec < 3600) return `${Math.floor(sec / 60)} 分鐘前同步`;
  return `${Math.floor(sec / 3600)} 小時前同步`;
}

export const PASS_MOD_CAPS: { key: "text" | "image" | "speech" | "transcription" | "music" | "video" | "dispatch"; label: string; tip?: string }[] = [
  { key: "text", label: "文字聊天" },
  { key: "image", label: "圖片生成" },
  { key: "speech", label: "語音合成" },
  { key: "transcription", label: "語音轉錄" },
  { key: "music", label: "音樂生成" },
  { key: "video", label: "短影片", tip: "預設依方案解鎖以避免單支短片快速耗盡體驗額度" },
  { key: "dispatch", label: "Agent 派工", tip: "透過雲端閘道替支援自訂端點的官方 CLI 注入憑證" },
];

export default function PassPanel(props: { pass: PassView; onScrollToKeys?: () => void }) {
  const { pass, onScrollToKeys } = props;
  const busy = useSettings((s) => s.passBusy);
  const [replacing, setReplacing] = useState(false);
  const [code, setCode] = useState("");
  const [showAdv, setShowAdv] = useState(false);
  const [customUrl, setCustomUrl] = useState(pass.base_url !== pass.default_base_url ? pass.base_url : "");
  const [err, setErr] = useState<string | null>(null);

  const st = pass.state;
  const showForm = !pass.configured || replacing;

  const submit = async () => {
    const trimmed = code.trim();
    if (!trimmed || busy) return;
    setErr(null);
    const r = await activatePass(trimmed, customUrl.trim() || undefined);
    if (!r.ok) {
      setErr(r.error || "邀請碼驗證未通過，請確認是否複製完整。");
      return;
    }
    setCode("");
    setReplacing(false);
  };

  const onKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "Enter" && !e.nativeEvent.isComposing) {
      e.preventDefault();
      void submit();
    }
  };

  if (showForm) {
    return (
      <div className="pass-panel" id="pass-panel">
        <div className="pass-top">
          <div>
            <div className="pass-title">
              <h3>OmniAPI Pass · 體驗通道</h3>
              <span className="pass-st muted">{replacing ? "更換邀請碼" : "尚未啟用"}</span>
            </div>
            <p className="pass-sub">
              有試玩邀請碼可以直接在這裡輸入開通，免填各家 API key 即可先體驗聊天與生圖；用完後可隨時補上個人金鑰無縫接手。
            </p>
          </div>
          {replacing ? (
            <button type="button" className="lnk" onClick={() => { setReplacing(false); setErr(null); }}>
              取消更換
            </button>
          ) : null}
        </div>
        <div className="pass-inp-row">
          <input
            className="pass-code-inp"
            type="text"
            value={code}
            onChange={(e) => setCode(e.target.value)}
            onKeyDown={onKeyDown}
            placeholder="貼上試玩邀請碼（例如 OMNI-XXXX-XXXX）"
            aria-label="試玩邀請碼"
            autoComplete="off"
            spellCheck={false}
          />
          <button type="button" className="stamp-btn" disabled={!code.trim() || busy} onClick={() => void submit()}>
            {busy ? "驗證中…" : "啟用邀請碼"}
          </button>
        </div>
        {err ? (
          <div className="pass-err" role="alert">
            {err}
          </div>
        ) : null}
        <div className="pass-adv">
          <button type="button" className="lnk" onClick={() => setShowAdv((v) => !v)}>
            {showAdv ? "收起體驗伺服器設定" : "自訂體驗伺服器網址（選填）"}
          </button>
          {showAdv ? (
            <div className="pass-adv-box">
              <label htmlFor="pass-base-url">
                預設連往官方體驗通道（<span className="code">{pass.default_base_url}</span>）；自架 Worker 時可在這裡覆寫：
              </label>
              <input
                id="pass-base-url"
                className="pass-url-inp"
                type="url"
                value={customUrl}
                onChange={(e) => setCustomUrl(e.target.value)}
                placeholder={pass.default_base_url}
                spellCheck={false}
              />
            </div>
          ) : null}
        </div>
      </div>
    );
  }

  const budget = st?.budget_usd ?? null;
  const spent = st?.spent_usd ?? null;
  const rem = st?.remaining_usd ?? null;
  const pct = budget && budget > 0 && rem !== null ? Math.max(0, Math.min(100, (rem / budget) * 100)) : pass.ui_status === "exhausted" ? 0 : 100;
  const isExhausted = pass.ui_status === "exhausted";
  const isLow = pass.ui_status === "low";
  const isPaused = pass.ui_status === "paused";
  const isBroken = pass.ui_status === "invalid" || pass.ui_status === "expired" || pass.ui_status === "revoked";
  const mods = st?.modalities ?? ["text", "image"];
  const provs = st?.providers ?? ["openrouter"];
  const allVendors = provs.includes("*") || provs.includes("all");
  const defaults = st?.default_models ?? {};
  const maskedCode = `${pass.code.prefix ? `${pass.code.prefix}-` : ""}••••${pass.code.last4 ? `-${pass.code.last4}` : ""}`;
  const expText = fmtDate(st?.expires_at);

  const badge = isExhausted ? (
    <span className="pass-st warn">額度已用盡</span>
  ) : isBroken ? (
    <span className="pass-st warn">{pass.ui_status === "expired" ? "已過期" : pass.ui_status === "revoked" ? "已停用" : "無法驗證"}</span>
  ) : isPaused ? (
    <span className="pass-st muted">已暫停</span>
  ) : isLow ? (
    <span className="pass-st warn">額度偏低（剩 {Math.round(pct)}%）</span>
  ) : (
    <span className="pass-st solid">體驗中 · 優先扣抵</span>
  );

  const note = isExhausted
    ? "這組邀請碼的額度已經全數使用完畢，過去的對話與作品全都好好留在本機。系統會自動改用你設定的個人 API key（若還沒填，可在下方挑一家補上）。"
    : isBroken
      ? st?.message || "這組邀請碼目前無法使用，請更換邀請碼或改用下方個人 API key。"
      : isPaused
        ? "你已手動暫停體驗通道，目前所有呼叫都會直接走下方自備的 API key。隨時可以一鍵恢復繼續使用剩餘額度。"
        : isLow
          ? "剩餘體驗額度不多了。建議提前在下方挑一家供應商貼上自己的 API key，用完當下會無縫接軌、不中斷對話。"
          : "路由順序：體驗額度優先 → 用盡或暫停後自動改用下方已設定的個人 API key。";

  return (
    <div className={`pass-panel${isExhausted || isBroken ? " is-empty" : ""}`} id="pass-panel">
      <div className="pass-top">
        <div>
          <div className="pass-title">
            <h3>OmniAPI Pass · {st?.label || "體驗通道"}</h3>
            {badge}
          </div>
          <p className="pass-sub">
            通行碼 <span className="code">{maskedCode}</span>
            {expText ? (
              <>
                {" · "}有效至 <span className="n">{expText}</span>
              </>
            ) : null}
            {" · "}
            {fmtAgo(st?.checked_at)}
            {st?.simulated ? " · 離線沙盒模擬" : null}
          </p>
        </div>
      </div>

      {budget !== null || rem !== null ? (
        <div className="pass-quota">
          <div className="pass-quota-nums">
            <div className="pass-quota-big n">
              {fmtUsd(rem, 4)}
              <small>剩餘{budget !== null ? ` / 總額 ${fmtUsd(budget, 2)}` : ""}</small>
            </div>
            <div className="pass-quota-meta">
              {spent !== null ? (
                <span>
                  已用 <b className="n">{fmtUsd(spent, 4)}</b>
                </span>
              ) : null}
              {budget !== null && budget > 0 ? (
                <span>
                  剩餘比例 <b className="n">{Math.round(pct)}%</b>
                </span>
              ) : null}
            </div>
          </div>
          <div className="pass-meter" role="progressbar" aria-valuenow={Math.round(pct)} aria-valuemin={0} aria-valuemax={100}>
            <div className={`pass-meter-fill${isLow || isExhausted ? " is-low" : ""}`} style={{ width: `${pct}%` }} />
          </div>
        </div>
      ) : null}

      <dl className="pass-kv-grid">
        <div className="pass-kv">
          <dt>開放能力</dt>
          <dd>
            {PASS_MOD_CAPS.map((item) => {
              const on = mods.includes(item.key);
              return (
                <span key={item.key} className={`pass-wg${on ? "" : " off"}`} title={on ? `此方案已開通${item.label}` : item.tip || `此方案尚未開通${item.label}`}>
                  {item.label}
                  {!on && (item.key === "video" || item.key === "dispatch") ? "（依方案解鎖）" : ""}
                </span>
              );
            })}
          </dd>
        </div>
        <div className="pass-kv">
          <dt>涵蓋通道與預設模型</dt>
          <dd>
            <span className="pass-wg">{allVendors ? "全原廠直連＋聚合通道" : provs.join(" · ")}</span>
            {defaults.cheap ? <span className="code">{defaults.cheap}</span> : null}
            {defaults.standard && defaults.standard !== defaults.cheap ? <span className="code">{defaults.standard}</span> : null}
            {defaults.image ? <span className="code">{defaults.image}</span> : null}
          </dd>
        </div>
      </dl>

      <div className="pass-note">{note}</div>

      <div className="pass-acts">
        {isExhausted || isLow ? (
          <button type="button" className="stamp-btn" onClick={onScrollToKeys}>
            補上個人 API key ↓
          </button>
        ) : null}
        {isPaused ? (
          <button type="button" className="stamp-btn" disabled={busy} onClick={() => void setPassEnabled(true)}>
            恢復優先使用
          </button>
        ) : !isExhausted && !isBroken ? (
          <button type="button" className="btn" disabled={busy} onClick={() => void setPassEnabled(false)}>
            暫停使用
          </button>
        ) : null}
        <button type="button" className="btn" disabled={busy} onClick={() => void refreshPass()}>
          {busy ? "同步中…" : "重新整理餘額"}
        </button>
        <button type="button" className="btn" disabled={busy} onClick={() => setReplacing(true)}>
          更換邀請碼
        </button>
        <button type="button" className="lnk" disabled={busy} onClick={() => void removePass()}>
          移除邀請碼
        </button>
      </div>
    </div>
  );
}
