import { Link } from "react-router-dom";
import NoProviderNotice from "@/components/NoProviderNotice";
import PassBanner from "@/components/PassBanner";
import StartComposer from "@/components/StartComposer";
import { shortCwd, splitTitle, usd } from "@/lib/format";
import { selectLiveIds, useBoard } from "@/store/board";

/* 獨立置中首頁 `/`（D94）：無歷史側欄的安靜書桌。
   同一張置中對話框可切換「聊天（預設／記憶上次）」或「派工」，送出後自動滑進對應工作台。
   下方僅在背景有執行中派工時露出一行紙底輕提示；平時完全留白。 */
export default function HomePage() {
  const liveIds = useBoard(selectLiveIds);
  const leadId = liveIds[0] ?? null;
  const leadRun = useBoard((s) => (leadId ? s.runs[leadId] ?? null : null));
  const leadNow = useBoard((s) => (leadId ? s.now[leadId] : undefined));

  const leadTitle = leadRun
    ? splitTitle(leadRun.title).t || leadRun.prompt?.slice(0, 36) || "（未命名工單）"
    : "";
  const proj = shortCwd(leadRun?.cwd);

  return (
    <section className="home-page wrap">
      <div className="home-stage">
        <div className="home-banners">
          <PassBanner compact />
          <NoProviderNotice compact />
        </div>

        <header className="home-head">
          <h1 className="home-title">想先聊聊想法，還是交辦施工？</h1>
          <p className="home-sub">聊天只讀你附上的檔案、不碰電腦資料夾；派工則交由原廠 Agent 進指定目錄改檔與跑測試。</p>
        </header>

        <StartComposer />

        {liveIds.length > 0 && leadRun ? (
          <Link
            className="home-live-bar is-live"
            to={`/runs/${encodeURIComponent(leadRun.id)}`}
            title="前往派工工作台查看即時進度與追問"
          >
            <span className="drum" aria-hidden="true" />
            <span className="home-live-main">
              <b>
                <span className="n">{liveIds.length}</span> 筆派工執行中
              </b>
              <span className="home-live-sep">：</span>
              <span className="home-live-title">{leadTitle}</span>
            </span>
            {proj ? <span className="dw-proj code">{proj}</span> : null}
            {leadNow?.text ? <span className="home-live-now">{leadNow.text}</span> : null}
            <span className="home-live-r">
              {leadRun.cost_usd != null ? <span className="n">{usd(leadRun.cost_usd, 4)}</span> : null}
              <span>查看與續派 →</span>
            </span>
          </Link>
        ) : null}
      </div>
    </section>
  );
}
