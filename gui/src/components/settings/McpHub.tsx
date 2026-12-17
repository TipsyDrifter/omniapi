import { useState, type ReactNode } from "react";
import type { McpClientItem } from "@/api/types";
import { connectAllDetectedMcp, connectMcpClient, logLocal, useSettings } from "@/store/settings";

type SnippetTab = "http" | "http_type" | "stdio" | "url";

async function copyClip(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    try {
      const ta = document.createElement("textarea");
      ta.value = text;
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand("copy");
      ta.remove();
      return ok;
    } catch {
      return false;
    }
  }
}

function whyText(reason: string, c: McpClientItem): ReactNode {
  if (reason === "no_config") {
    return (
      <>
        找不到初始設定檔 <span className="code">{c.path}</span>。請先啟動一次 {c.name} 讓它建立設定檔，再回來按「接上」。
      </>
    );
  }
  if (reason === "unreadable") {
    return (
      <>
        <span className="code">{c.path}</span> 目前語法不完整（可能手動編輯時漏了括號或引號），為保護你的設定未自動覆寫，修正後再試一次即可。
      </>
    );
  }
  if (reason === "write_failed") {
    return <>無法寫入設定檔（可能正被程式鎖定或權限不足），請先關閉 {c.name} 再試一次。</>;
  }
  if (reason === "not_installed") {
    return <>這台電腦尚未偵測到 {c.name}。</>;
  }
  return <>{c.message || `無法自動寫入（${reason}）。`}</>;
}

function ClientRow({ c }: { c: McpClientItem }) {
  const busy = useSettings((s) => s.mcpBusy);
  const err = useSettings((s) => s.mcpErrors[c.id]);
  const isBusy = busy === c.id || busy === "all";

  let badge: ReactNode;
  let sub: ReactNode;
  let act: ReactNode = null;

  if (c.state === "connected") {
    badge = <span className="st ok">已接上</span>;
    sub = <span>{c.reload_hint}</span>;
  } else if (c.state === "missing") {
    badge = <span className="st none">還沒接上</span>;
    sub = (
      <span>
        {c.will_create_file ? "按下去會建立設定檔並寫入 " : "按下去只會新增 "}
        <span className="code">{c.entry_name}</span>，不影響其他設定。
      </span>
    );
    act = (
      <button type="button" className="btn solid" disabled={!!busy} onClick={() => void connectMcpClient(c.id, c.name)}>
        {isBusy ? "寫入中…" : "接上"}
      </button>
    );
  } else if (c.state === "other") {
    const curTarget = c.entry?.url ?? c.entry?.command ?? c.entry?.type ?? "其他位置";
    badge = <span className="st off">指向別處</span>;
    sub = (
      <span>
        目前指向 <span className="code">{curTarget}</span>；改指這裡前會先自動備份舊設定。
      </span>
    );
    act = (
      <button type="button" className="btn" disabled={!!busy} onClick={() => void connectMcpClient(c.id, c.name)}>
        {isBusy ? "寫入中…" : "改指這個服務"}
      </button>
    );
  } else if (c.state === "no_config") {
    badge = <span className="st off">請先開過一次</span>;
    sub = <span>{whyText("no_config", c)}</span>;
  } else if (c.state === "unreadable") {
    badge = <span className="st error">設定檔有誤</span>;
    sub = <span>{whyText("unreadable", c)}</span>;
  } else {
    badge = <span className="st none">未偵測到</span>;
    sub = <span>{c.note}</span>;
  }

  return (
    <div className={`mcp-row${c.state === "connected" ? " is-ok" : ""}`} data-client={c.id}>
      <div className="mcp-who">
        <b>{c.name}</b>
        <span className="code">{c.path}</span>
      </div>
      <div className="mcp-st">
        {badge}
        <small>{sub}</small>
      </div>
      <div className="mcp-act">{act}</div>
      {err ? (
        <div className="warn mcp-err" role="alert">
          <b>沒接上</b>：{whyText(err.reason, c)}
        </div>
      ) : null}
    </div>
  );
}

/** 多客戶端 MCP 連接中心：自動偵測這台電腦上的 Agent 工具並一鍵寫入，附通用設定複製區。
    compact=true 用於首次引導完成頁（只列出已偵測到的工具，不展開下方手動 JSON 區）。 */
export default function McpHub({ compact = false }: { compact?: boolean }) {
  const data = useSettings((s) => s.mcpClients);
  const busy = useSettings((s) => s.mcpBusy);
  const [tab, setTab] = useState<SnippetTab>("http");
  const [copied, setCopied] = useState(false);

  if (!data) return null;

  const detected = data.clients.filter((c) => c.detected);
  const undetected = data.clients.filter((c) => !c.detected);
  const { actionable, connected } = data.summary;

  if (compact && detected.length === 0) return null;

  const snippetText =
    tab === "http"
      ? data.snippets.http_json
      : tab === "http_type"
        ? data.snippets.http_type_json
        : tab === "stdio"
          ? data.snippets.stdio_json
          : data.snippets.url;

  const onCopy = async () => {
    const ok = await copyClip(snippetText);
    if (ok) {
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2200);
      if (!compact) logLocal(["已複製 MCP 設定內容"]);
    } else if (!compact) {
      logLocal(["瀏覽器不允許自動複製，請手動選取下方文字"]);
    }
  };

  return (
    <div className={`cmc mcp-hub${compact ? " is-compact" : ""}`} id={compact ? undefined : "claude-mcp"}>
      <div className="mcp-hd">
        <div>
          <h5>
            {compact ? "順手接上這台電腦的 Agent 工具" : "② 外部 Agent 工具箱接線"}
            <small>MCP</small>
          </h5>
          <p>
            接上後，你平常用的開發助手就能直接呼叫這裡的生圖、配音、生音樂、短片、跨模型聊天與派工（端點{" "}
            <span className="code">{data.url}</span>）。
          </p>
        </div>
        {actionable > 0 ? (
          <button
            type="button"
            className="btn solid mcp-all"
            disabled={!!busy}
            onClick={() => void connectAllDetectedMcp()}
          >
            {busy === "all" ? "正在寫入…" : `一鍵接上已安裝工具（${actionable}）`}
          </button>
        ) : detected.length > 0 && connected === detected.length ? (
          <span className="done-stamp solid">已安裝的 <span className="n">{connected}</span> 款皆已接上</span>
        ) : null}
      </div>

      {detected.length > 0 ? (
        <div className="mcp-list" role="list" aria-label="這台電腦上偵測到的 Agent 工具">
          {detected.map((c) => (
            <ClientRow key={c.id} c={c} />
          ))}
        </div>
      ) : (
        <p className="mcp-empty">
          尚未在預設路徑偵測到常見的 Agent 工具；若裝在自訂位置或使用其他支援 MCP 的軟體，可直接複製下方設定貼上。
        </p>
      )}

      {!compact && undetected.length > 0 ? (
        <details className="mcp-more">
          <summary>
            未在這台電腦偵測到的工具（<span className="n">{undetected.length}</span> 款：{undetected.map((u) => u.name).join("、")}）
          </summary>
          <div className="mcp-list is-muted">
            {undetected.map((c) => (
              <ClientRow key={c.id} c={c} />
            ))}
          </div>
        </details>
      ) : null}

      {!compact ? (
        <div className="mcp-snip">
          <div className="mcp-snip-bar">
            <span className="lbl">通用設定複製</span>
            <div className="sseg" role="tablist" aria-label="MCP 設定格式">
              <button type="button" role="tab" aria-selected={tab === "http"} aria-pressed={tab === "http"} onClick={() => setTab("http")}>
                HTTP 通用 JSON
              </button>
              <button type="button" role="tab" aria-selected={tab === "http_type"} aria-pressed={tab === "http_type"} onClick={() => setTab("http_type")}>
                帶 type 欄位
              </button>
              <button type="button" role="tab" aria-selected={tab === "stdio"} aria-pressed={tab === "stdio"} onClick={() => setTab("stdio")}>
                stdio 本機啟動
              </button>
              <button type="button" role="tab" aria-selected={tab === "url"} aria-pressed={tab === "url"} onClick={() => setTab("url")}>
                僅網址
              </button>
            </div>
            <button type="button" className="btn soft mcp-copy" onClick={() => void onCopy()}>
              {copied ? "✓ 已複製" : "複製"}
            </button>
          </div>
          <pre className="mcp-pre">
            <code>{snippetText}</code>
          </pre>
          <small className="mcp-snip-note">
            {tab === "stdio"
              ? "適合不支援 HTTP MCP 的桌面端軟體（如舊版 Claude Desktop）；每次對話獨立啟動行程，作品與帳單仍寫入同一顆資料庫。"
              : tab === "url"
                ? "在支援 Streamable HTTP 的工具裡選擇 HTTP 類型並貼上這個網址即可。"
                : "優先推薦走 HTTP 連向常駐服務，派工、作品牆與費用會即時同步更新。"}
          </small>
        </div>
      ) : null}
    </div>
  );
}
