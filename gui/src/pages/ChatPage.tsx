import { useCallback, useEffect, useRef, useState, type CSSProperties, type KeyboardEvent, type PointerEvent as ReactPointerEvent } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { ChatList, ChatView, NewChat, preloadMarkdown } from "@/components/chat";
import PassBanner from "@/components/PassBanner";
import { useSidebarShortcut } from "@/components/SidebarToggle";
import { useTier } from "@/lib/rwd";
import { loadChats, selectChatDeleted, useChat } from "@/store/chat";
import { clampChatSideWidth, DEFAULT_CHAT_SIDE_WIDTH, MAX_CHAT_SIDE_WIDTH, MIN_CHAT_SIDE_WIDTH, readChatSideWidth, saveChatSideWidth, useSideCollapsed } from "@/themes";

/* 聊天 `/chat`、`/chat/:id`：兩欄＋可拖曳分隔線（記住使用者偏好的左欄寬度）。
   左＝對話清單（欄內捲）；右＝對話（表頭＋訊息區內捲＋貼底輸入列）或空白新對話。整頁不出現直向捲軸。
   開著的對話被刪掉：換到清單裡的下一筆，清單空了就回空白新對話。 */
export default function ChatPage() {
  useSidebarShortcut();
  const tier = useTier();
  const [collapsed] = useSideCollapsed();
  const sideHidden = collapsed && tier !== "s";
  const { id } = useParams();
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const [listErr, setListErr] = useState<string | null>(null);
  const [sideW, setSideW] = useState<number>(() => readChatSideWidth());
  const [dragging, setDragging] = useState(false);
  const secRef = useRef<HTMLElement>(null);
  const deletedNext = useChat(selectChatDeleted(id));
  useEffect(() => {
    preloadMarkdown();
    loadChats()
      .then(() => setListErr(null))
      .catch((e: unknown) => setListErr(e instanceof Error ? e.message : String(e)));
  }, []);
  useEffect(() => {
    if (deletedNext === undefined) return;
    navigate(deletedNext ? `/chat/${encodeURIComponent(deletedNext)}` : "/chat", { replace: true });
  }, [deletedNext, navigate]);

  const onResizeStart = useCallback(
    (e: ReactPointerEvent<HTMLDivElement>) => {
      if (e.button !== 0) return;
      e.preventDefault();
      const startX = e.clientX;
      const startW = sideW;
      setDragging(true);
      let latest = startW;
      const onMove = (ev: PointerEvent) => {
        const containerW = secRef.current?.clientWidth ?? window.innerWidth;
        const maxAllowed = Math.min(MAX_CHAT_SIDE_WIDTH, Math.max(MIN_CHAT_SIDE_WIDTH, containerW - 380));
        latest = Math.round(Math.min(maxAllowed, Math.max(MIN_CHAT_SIDE_WIDTH, startW + (ev.clientX - startX))));
        setSideW(latest);
      };
      const onUp = () => {
        setDragging(false);
        saveChatSideWidth(latest);
        window.removeEventListener("pointermove", onMove);
        window.removeEventListener("pointerup", onUp);
        window.removeEventListener("pointercancel", onUp);
      };
      window.addEventListener("pointermove", onMove);
      window.addEventListener("pointerup", onUp);
      window.addEventListener("pointercancel", onUp);
    },
    [sideW],
  );

  const onResizerKey = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
      e.preventDefault();
      const next = clampChatSideWidth(sideW + (e.key === "ArrowRight" ? 16 : -16));
      setSideW(next);
      saveChatSideWidth(next);
    } else if (e.key === "Home") {
      e.preventDefault();
      const next = saveChatSideWidth(DEFAULT_CHAT_SIDE_WIDTH);
      setSideW(next);
    }
  };

  const resetWidth = () => {
    const next = saveChatSideWidth(DEFAULT_CHAT_SIDE_WIDTH);
    setSideW(next);
  };

  // 手機（S 段）清單與對話拆成兩層（rwd.css）：/chat＝清單；/chat/:id 與 /chat?new＝對話那一層（返回列「‹ 聊天」）
  const thread = !!id || params.has("new");
  const style = { "--chat-side-w": `${sideW}px` } as CSSProperties;
  return (
    <section
      ref={secRef}
      className={`chatpage wrap${thread ? " is-thread" : ""}${sideHidden ? " is-collapsed" : ""}${dragging ? " is-resizing" : ""}`}
      style={style}
    >
      <ChatList activeId={id} error={listErr} />
      <div
        className="chat-resizer"
        role="separator"
        aria-orientation="vertical"
        aria-label="拖曳調整對話清單寬度（雙擊還原預設）"
        aria-valuenow={sideW}
        aria-valuemin={MIN_CHAT_SIDE_WIDTH}
        aria-valuemax={MAX_CHAT_SIDE_WIDTH}
        tabIndex={0}
        title="拖曳調整左欄寬度 · 雙擊還原預設"
        onPointerDown={onResizeStart}
        onDoubleClick={resetWidth}
        onKeyDown={onResizerKey}
      />
      <div className="chat-main">
        <PassBanner compact />
        {id ? (
          <ChatView key={id} id={id} />
        ) : (
          <>
            <div className="ctxbar">
              <Link className="back" to="/chat">
                ‹ 聊天
              </Link>
              <span className="t">新聊天</span>
            </div>
            <NewChat />
          </>
        )}
      </div>
    </section>
  );
}
