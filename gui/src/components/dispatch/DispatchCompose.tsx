import SidebarToggle from "@/components/SidebarToggle";
import StartComposer from "@/components/StartComposer";
import { selectLiveIds, useBoard } from "@/store/board";

/* 派工工作台右欄：原地發起新派工（與首頁、新聊天共用同一顆 StartComposer，視覺與草稿記憶完全一致）。 */
export default function DispatchCompose() {
  const liveCount = useBoard(selectLiveIds).length;
  return (
    <div className="chatbox dw-compose-box">
      <div className="ch-head">
        <div className="rail-bar">
          <SidebarToggle liveCount={liveCount} />
        </div>
        <span className="ch-title static">新派工</span>
        <span className="ch-stat">讓外部官方 CLI 進專案資料夾改檔與跑指令；按 Ctrl+B 可隨時收合左側清單</span>
      </div>
      <div className="ws-compose-scroll">
        <div className="ws-compose-center">
          <StartComposer fixedMode="dispatch" />
        </div>
      </div>
    </div>
  );
}
