import { Link, NavLink, useLocation } from "react-router-dom";
import { headDate } from "@/lib/format";
import { selectLiveIds, useBoard } from "@/store/board";
import { selectRunningCount, useMake } from "@/store/make";
import { useWorks } from "@/store/works";
import { selectNoKey, useSettings } from "@/store/settings";
import { useRunningHover } from "./RunningHover";

/* 頂欄：wordmark（制作所）、導覽（三組對齊三大動作：派工・聊天・生成｜作品・費用｜模型・設定）、日期。
   外觀與主題設定統一收在「設定 → 外觀與操作」，不佔用頂欄空間。
   「派工」「生成」旁的小章＝進行中的件數（0 件不顯示）。
   RWD（styles/rwd.css）：L 拿掉導覽的拉丁小字；M 拿掉「制作所」與日期；
   S 只留 wordmark，導覽換成底部分頁列（TabBar）。 */

export default function TopBar() {
  const liveRuns = useBoard(selectLiveIds).length;
  const running = useMake(selectRunningCount);
  const unseen = useWorks((s) => s.unseen);
  const noKey = useSettings(selectNoKey);
  const hover = useRunningHover();
  const { pathname } = useLocation();
  const onHome = pathname === "/";
  const onDispatch = pathname === "/dispatch" || pathname.startsWith("/runs/");
  const dateText = headDate();
  return (
    <header className="top wrap">
      <div className="logo">
        <Link
          to="/"
          className={`logo-link${onHome ? " is-home" : ""}`}
          aria-current={onHome ? "page" : undefined}
          title="回到首頁"
        >
          <span className="ovp" data-t="OmniAPI">
            OmniAPI
          </span>
          <small>制作所</small>
        </Link>
      </div>
      <nav aria-label="主導覽">
        <Link
          to="/dispatch"
          aria-current={onDispatch ? "page" : undefined}
          title={liveRuns ? `派工工作台（${liveRuns} 筆進行中）` : "派工工作台：交給外部 Agent 進專案資料夾改檔施工與即時追問"}
          aria-label={liveRuns ? `派工（${liveRuns} 筆執行中）` : undefined}
        >
          派工<span>DISPATCH</span>
          {liveRuns ? (
            <em className="navct" title={`${liveRuns} 筆派工正在執行`}>
              <span className="drum" aria-hidden="true" />
              {liveRuns}
            </em>
          ) : null}
        </Link>
        <NavLink to="/chat" title="討論室：與各家文字模型多輪對話、傳檔案討論，不碰專案資料夾">
          聊天<span>CHAT</span>
        </NavLink>
        <NavLink
          to="/make"
          {...hover.handlers}
          title={running ? undefined : "交件櫃台：單次生成圖片、語音、音樂、逐字稿與短片"}
          aria-label={running ? `生成（${running} 件生成中）` : undefined}
        >
          生成<span>MAKE</span>
          {running ? (
            <em className="navct" title={`${running} 件正在生成`}>
              <span className="drum" aria-hidden="true" />
              {running}
            </em>
          ) : null}
        </NavLink>
        <i className="navsep" aria-hidden="true" />
        <NavLink to="/works" title="作品牆：所有入口產出的圖、音、歌、短片與逐字稿">
          作品<span>WORKS</span>
          {unseen ? (
            <em className="navct new" title={`離開作品牆後新完成 ${unseen} 件`}>
              新 {unseen}
            </em>
          ) : null}
        </NavLink>
        <NavLink to="/costs" title="費用帳冊與單次呼叫紀錄檢視器">
          費用<span>LEDGER</span>
        </NavLink>
        <i className="navsep" aria-hidden="true" />
        <NavLink to="/models" title="跨模態模型目錄、線上狀態、定價與排行榜">
          模型<span>MODELS</span>
        </NavLink>
        <NavLink to="/settings" title="API key、等級別名、預設模型、外觀與外部 Agent 接線">
          設定<span>SETTINGS</span>
          {noKey ? (
            <em className="navct need" title="還沒有設定任何 API key">
              缺 key
            </em>
          ) : null}
        </NavLink>
      </nav>
      {hover.card}
      <div className="top-r">
        <span className="date">{dateText}</span>
        {__OMNI_SANDBOX__ ? <span className="sample" title="目前連線至隔離測試沙盒，不會改動真實資料或扣款">沙盒</span> : null}
      </div>
      <div className="kyo-obi" aria-hidden="true">
        <span className="line" />
        <span className="pt" />
        <span className="cap">霜月 · {dateText}</span>
        <span className="pt" />
        <span className="line" />
      </div>
    </header>
  );
}
