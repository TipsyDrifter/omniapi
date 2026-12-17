import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import type { ChatSummary } from "@/api/types";
import SidebarToggle from "@/components/SidebarToggle";
import { dt, usd } from "@/lib/format";
import { cleanModelName } from "@/lib/modelDisplay";
import { useTier } from "@/lib/rwd";
import { sendKeyName, useSendKey } from "@/lib/sendKey";
import { selectChatList, useChat } from "@/store/chat";
import { selectChatsGenerating, useMake } from "@/store/make";

/* 左欄：對話清單（與 DispatchList 100% 對稱骨架：新增鈕＋側欄收合鈕＋即時搜尋＋清單）。
   平時純淨紙墨，僅正在回覆或生成中的對話點亮主題專屬動態指示器。 */

export interface ChatListProps {
  activeId?: string;
  error?: string | null;
}

export default function ChatList({ activeId, error }: ChatListProps) {
  const list = useChat(selectChatList);
  const loaded = useChat((s) => s.listLoaded);
  const liveIds = useChat((s) => Object.keys(s.live).sort().join(","));
  const liveSet = new Set(liveIds ? liveIds.split(",") : []);
  const genIds = useMake(selectChatsGenerating);
  const [sendKey] = useSendKey();
  const tier = useTier();
  const [query, setQuery] = useState("");

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return list;
    return list.filter((c) => {
      const hay = `${c.title ?? ""} ${c.model ?? ""} ${c.model ? cleanModelName(null, c.model) : ""} ${c.id}`.toLowerCase();
      return hay.includes(q);
    });
  }, [list, query]);

  const emptyFiltered = loaded && list.length > 0 && filtered.length === 0;

  return (
    <div className="chat-side">
      <div className="sechead chat-sechead">
        <h2>
          <span className="ovp" data-t="Chat">
            Chat
          </span>
        </h2>
        <span className="zh">聊天</span>
        <div className="side-head-acts">
          <Link className="chat-new" to={tier === "s" ? "/chat?new=1" : "/chat"} aria-current={activeId || tier === "s" ? undefined : "page"}>
            ＋ 新聊天
          </Link>
          <SidebarToggle />
        </div>
      </div>

      <div className="dw-filter chat-filter">
        <input
          type="search"
          className="dp-in dw-search"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="搜尋對話標題或模型…"
          aria-label="搜尋聊天對話"
        />
      </div>

      <div className="chat-list" role="list">
        {error ? (
          <div className="warn">
            <b>讀不到聊天清單</b>：{error}
          </div>
        ) : null}
        {!loaded && !error ? <div className="feed-empty">載入中…</div> : null}
        {loaded && list.length === 0 ? (
          <div className="chat-list-empty">
            <p>還沒有留存的對話。</p>
            <p>在右側寫下第一則訊息、按 {sendKeyName(sendKey)} 即可開始討論。</p>
          </div>
        ) : null}
        {emptyFiltered ? (
          <div className="chat-list-empty">
            <p>找不到符合條件的對話。</p>
            <button type="button" className="dp-mini" onClick={() => setQuery("")}>
              清除搜尋
            </button>
          </div>
        ) : null}
        {filtered.map((c) => (
          <ChatItem
            key={c.id}
            c={c}
            active={c.id === activeId}
            live={c.live === true || liveSet.has(c.id)}
            generating={genIds.includes(c.id)}
            genCost={c.generation_cost_usd ?? undefined}
          />
        ))}
      </div>
    </div>
  );
}

function ChatItem({ c, active, live, generating, genCost }: { c: ChatSummary; active: boolean; live: boolean; generating: boolean; genCost?: number }) {
  const chatCost = (c.priced ?? 0) === 0 && c.unpriced > 0 ? null : c.cost_usd;
  const cost = chatCost == null && genCost == null ? null : usd((chatCost ?? 0) + (genCost ?? 0), 4);
  const fullTitle = c.title || "（未命名）";
  const costNotes = [genCost != null ? `含在這段聊天裡生成的 ${usd(genCost, 4)}` : "", c.unpriced > 0 ? `另有 ${c.unpriced} 則未計價` : ""].filter(Boolean).join("；");
  const modelTitle = c.model ? cleanModelName(null, c.model) : "—";
  const isLiveNow = live || generating;

  return (
    <Link role="listitem" className={`ci${isLiveNow ? " is-live" : ""}`} to={`/chat/${encodeURIComponent(c.id)}`} aria-current={active ? "page" : undefined}>
      <span className="chat-ci-row">
        {isLiveNow ? <span className="drum" aria-hidden="true" /> : null}
        <span className="ci-title" title={fullTitle}>
          {fullTitle}
        </span>
        {live ? <span className="cm-tag on">回覆中</span> : null}
        {generating ? (
          <span className="cm-tag on" title="這段聊天裡按了生成的，還在做">
            生成中
          </span>
        ) : null}
      </span>
      <span className="chat-ci-meta" title={`${c.model ?? "—"} · ${dt(c.updated_at)} · ${c.n_messages} 則${cost ? ` · ${cost}` : ""}${costNotes ? `（${costNotes}）` : ""}`}>
        <span className="ci-model">{modelTitle}</span>
        <span className="ci-r">
          <span className="n">{dt(c.updated_at)}</span>
          {cost ? (
            <span className="n">
              {cost}
              {c.unpriced > 0 ? "＋" : ""}
            </span>
          ) : (
            <span className="na">未計價</span>
          )}
        </span>
      </span>
    </Link>
  );
}
