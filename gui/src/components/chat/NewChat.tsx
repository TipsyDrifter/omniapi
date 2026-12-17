import SidebarToggle from "@/components/SidebarToggle";
import StartComposer from "@/components/StartComposer";

/* 右欄・空白新聊天（`/chat`）：與首頁、新派工共用同一顆置中 StartComposer，
   支援按 Ctrl+B 收起左側對話清單專注撰寫或拖入多檔案共讀。 */
export default function NewChat() {
  return (
    <div className="chatbox">
      <div className="ch-head">
        <div className="rail-bar">
          <SidebarToggle />
        </div>
        <span className="ch-title static">新聊天</span>
        <span className="ch-stat">支援貼上或拖入圖片、PDF、試算表與錄音共讀；按 Ctrl+B 可隨時收合左側清單</span>
      </div>
      <div className="ws-compose-scroll">
        <div className="ws-compose-center">
          <StartComposer fixedMode="chat" />
        </div>
      </div>
    </div>
  );
}
