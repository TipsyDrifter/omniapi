import { useState } from "react";
import { useNavigate } from "react-router-dom";
import type { ChatMessage, ReasoningEffort } from "@/api/types";
import { effortsOf } from "@/lib/catalog";
import { sendHint, useSendKey } from "@/lib/sendKey";
import { createChat, localMessage, type OutgoingAttachment } from "@/store/chat";
import { useSettings } from "@/store/settings";
import ChatDock from "./ChatDock";
import { UserMessage } from "./Message";
import { resolveChatModel, useModels } from "./useModels";

/* 右欄・空白新對話（/chat）：沒有訊息區，中間放引導；貼底區同一條細列＋輸入列。
   送出第一則＝建立對話（帶模型、system prompt 與附件）→ 換到 /chat/:id。
   送出當下引導換成那一則（含附件），不等後端。 */

export default function NewChat() {
  const navigate = useNavigate();
  // 1.3-M4：一開始用設定頁的「預設聊天」（等級別名或模型 id）；使用者在細列挑過就照挑的
  const defChat = useSettings((s) => s.settings?.defaults.chat.model ?? null);
  const [picked, setModel] = useState<string | null>(null);
  const [effort, setEffort] = useState("");
  const model = picked ?? defChat ?? "cheap";
  const models = useModels();
  const efforts = effortsOf(resolveChatModel(model, models).entry);
  const activeEffort = effort && efforts.includes(effort) ? effort : "";
  const [system, setSystem] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [pending, setPending] = useState<ChatMessage | null>(null);
  const [sendKey] = useSendKey();

  const onSend = async (text: string, attachments: OutgoingAttachment[]): Promise<boolean> => {
    setErr(null);
    setPending(localMessage("", text, attachments));
    try {
      const id = await createChat({
        model,
        system: system || undefined,
        message: text,
        attachments,
        params: activeEffort ? { reasoning_effort: activeEffort as ReasoningEffort } : undefined,
      });
      navigate("/chat/" + encodeURIComponent(id), { replace: true });
      return true;
    } catch (e) {
      setPending(null);
      setErr(e instanceof Error ? e.message : String(e));
      return false;
    }
  };

  return (
    <div className="chatbox">
      <div className="ch-head">
        <span className="ch-title static">新聊天</span>
      </div>
      {pending ? (
        <div className="ch-feed">
          <UserMessage msg={pending} />
        </div>
      ) : (
        <div className="ch-intro">
          <h1>留一段話，開始討論</h1>
          <p>
            在下方寫下問題並按 {sendHint(sendKey)}，回覆會逐字浮現。送出前可在細列挑選模型（預設 <span className="code">{defChat ?? "cheap"}</span>）或設定系統提示詞；對談途中也能隨時換模型，每則回覆都會如實標註模型與花費。
          </p>
          <p>
            支援直接貼上或拖入圖片、PDF、文件、試算表與錄音共讀。聊天只會讀取你附上的檔案，絕不觸碰電腦裡的其他資料夾；若需進專案改檔施工請點右上角「＋新委託」選派工，單次產出圖影聲曲請前往「生成」。
          </p>
        </div>
      )}
      <ChatDock
        model={model}
        onModel={setModel}
        effort={activeEffort}
        onEffort={setEffort}
        system={system}
        onSystem={setSystem}
        systemMode="draft"
        live={false}
        onSend={onSend}
        notices={[
          err ? (
            <div key="send" className="warn" role="alert">
              <b>未能送出訊息</b>：{err}
            </div>
          ) : null,
        ]}
        autoFocus
      />
    </div>
  );
}
