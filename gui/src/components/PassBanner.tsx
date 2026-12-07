import { useState } from "react";
import { Link } from "react-router-dom";
import { dismissPassFallback, useSettings } from "@/store/settings";

/** 聊天頁／生成頁的 OmniAPI Pass 狀態提示帶：
 *  1. 剛觸發「體驗額度用盡 → 自動接軌個人 BYOK Key」時，輕聲告知不打斷對話；
 *  2. 純試玩（尚無個人 Key）遇到額度用盡時，溫柔提醒資料完好並導去設定補 Key 或換碼；
 *  3. 額度偏低（剩餘 ≤15% 或 ≤$0.20）且沒有任何個人 Key 時，提前提醒可補 Key。 */
export default function PassBanner(props: { compact?: boolean }) {
  const settings = useSettings((s) => s.settings);
  const fallback = useSettings((s) => s.passFallback);
  const [lowDismissed, setLowDismissed] = useState(false);

  const pass = settings?.pass;
  const hasAnyByok = settings ? Object.values(settings.providers).some((p) => p.key.set && p.enabled) : false;

  // 1) 剛自動接軌 BYOK
  if (fallback) {
    return (
      <div className={`pass-banner${props.compact ? " is-compact" : ""}`} role="status">
        <div className="pb-copy">
          <b>試玩體驗額度已用完，已自動切換為你的個人 API key</b>
          <p>
            剛才這則已無縫改由 <span className="code">{fallback.provider || fallback.model}</span> 接手並照常記帳，不需中斷視窗。
          </p>
        </div>
        <div className="pb-acts">
          <button type="button" className="btn" onClick={dismissPassFallback}>
            知道了
          </button>
          <Link className="lnk" to="/settings?sec=s-keys">
            查看設定
          </Link>
        </div>
      </div>
    );
  }

  if (!pass?.configured) return null;

  // 2) 純試玩遇到額度用盡（且尚未設個人 Key）
  if (pass.ui_status === "exhausted" && !hasAnyByok) {
    return (
      <div className={`pass-banner is-exhausted${props.compact ? " is-compact" : ""}`} role="status">
        <div className="pb-copy">
          <b>這組試玩邀請碼的體驗額度已用完</b>
          <p>你剛才聊過的對話與生成的作品全都好好留在本機。到設定頁補上自己的 API key，或換一組新的邀請碼，就能立刻接著繼續。</p>
        </div>
        <div className="pb-acts">
          <Link className="stamp-btn" to="/settings?sec=s-keys">
            去設定補上 API key →
          </Link>
        </div>
      </div>
    );
  }

  // 3) 額度偏低且還沒備個人 Key（可收起）
  if (pass.ui_status === "low" && !hasAnyByok && !lowDismissed) {
    const rem = pass.state?.remaining_usd;
    return (
      <div className={`pass-banner${props.compact ? " is-compact" : ""}`} role="status">
        <div className="pb-copy">
          <b>
            試玩體驗額度快用完了{rem !== null && rem !== undefined ? `（剩餘 $${rem.toFixed(4)}）` : ""}
          </b>
          <p>先到設定頁貼上一把自己的 API key，額度用完當下就會自動無縫接軌。</p>
        </div>
        <div className="pb-acts">
          <Link className="btn" to="/settings?sec=s-keys">
            去設定補 key
          </Link>
          <button type="button" className="lnk" onClick={() => setLowDismissed(true)}>
            稍後再說
          </button>
        </div>
      </div>
    );
  }

  return null;
}
