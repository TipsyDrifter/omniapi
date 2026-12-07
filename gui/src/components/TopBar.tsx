import { Link, NavLink } from "react-router-dom";
import { headDate } from "@/lib/format";
import { selectRunningCount, useMake } from "@/store/make";
import { useWorks } from "@/store/works";
import { selectNoKey, useSettings } from "@/store/settings";
import { useRunningHover } from "./RunningHover";

/* 頂欄：wordmark（制作所）、導覽（三組：看板・聊天・生成｜作品・費用｜模型・設定）、日期、「＋新委託」。
   外觀與主題設定統一收在「設定 → 外觀與操作」，不佔用頂欄空間。
   「生成」旁的小章＝進行中的生成件數（0 件不顯示）。
   RWD（styles/rwd.css）：L 拿掉導覽的拉丁小字；M 拿掉「制作所」與日期；
   S 只留 wordmark 與「＋新委託」，導覽換成底部分頁列（TabBar）。 */

export default function TopBar() {
  const running = useMake(selectRunningCount);
  const unseen = useWorks((s) => s.unseen);
  const noKey = useSettings(selectNoKey);
  const hover = useRunningHover();
  const dateText = headDate();
  return (
    <header className="top wrap">
      <div className="logo">
        <span className="ovp" data-t="OmniAPI">
          OmniAPI
        </span>
        <small>制作所</small>
      </div>
      <nav aria-label="主導覽">
        <NavLink to="/" end title="派工看板：監看進資料夾施工的外部 Agent 與歷史紀錄">
          看板<span>BOARD</span>
        </NavLink>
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
        {__OMNI_SANDBOX__ ? <span className="sample" title="目前連線至隔離測試沙盒（7799），不會改動真實資料或扣款">沙盒</span> : null}
        <Link className="stamp-btn top-new" to="/new" title="建立新委託：派工給 Agent 進資料夾施工，或開一段新聊天" style={{ textDecoration: "none" }}>
          <b>+</b>新委託
        </Link>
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
