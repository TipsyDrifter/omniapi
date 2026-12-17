import type { ExternalTool, McpClientItem, ToolInstallJob, ToolsResponse } from "@/api/types";
import { hhmm } from "@/lib/catalog";
import { connectMcpClient, installExternalTool, loadTools, syncExternalToolsPath, useSettings } from "@/store/settings";

/* 這台電腦上的外部工具（GET /api/tools）：
   - 設定頁預設模式：與 McpHub 一致的三欄式結構語彙（① 必備與派工引擎），裝完 CLI 後可直接連動接線至 MCP。
   - compact 模式：供首次引導頁窄側欄使用。 */

const FEATURE: Record<string, string> = {
  "dispatch.search": "派工時讓 agent 上網搜尋（搜尋工具用 npx 啟動）",
  "speech.gemini_mp3": "把 Gemini 的語音轉成 MP3",
  "video.poster": "抽取短片第一格封面縮圖",
  "dispatch.claude": "派工給 Claude Code（Claude、DeepSeek、MiniMax、Moonshot、Z.ai、Qwen 相容兜底與 OpenRouter 走它）",
  "dispatch.claude_subscription": "用訂閱派工給 Claude Code，不需要 API key",
  "dispatch.codex": "派工給 Codex（OpenAI 模型的派工）",
  "dispatch.gemini": "派工給 Gemini CLI（Gemini 模型的派工）",
  "dispatch.qwen": "派工給 Qwen Code（Qwen 原廠直連派工）",
  "dispatch.kimi": "派工給 Kimi Code（Moonshot / Kimi 原廠直連派工）",
  "dispatch.vibe": "派工給 Mistral Vibe（Mistral 原廠直連派工）",
  "dispatch.grok": "派工給 Grok Build（xAI / Grok 原廠直連派工）",
};

function formatVersion(v: string | null | undefined): string | null {
  if (!v) return null;
  const s = v.trim();
  if (!s || s.length > 16) return null;
  return /^v/i.test(s) ? s : `v${s}`;
}

function HubToolRow({
  t,
  job,
  nodeFound,
  claudeFound,
  linkedMcp,
}: {
  t: ExternalTool;
  job?: ToolInstallJob;
  nodeFound: boolean;
  claudeFound: boolean;
  linkedMcp?: McpClientItem;
}) {
  const mcpBusy = useSettings((s) => s.mcpBusy);
  const ok = t.found;
  const uses = t.features.map((f) => FEATURE[f]).filter(Boolean);
  const act = t.install_action;
  const running = job?.state === "running";
  const needNode = !!act?.requires_node && !nodeFound;
  const needClaude = t.id === "claude_login" && !claudeFound;
  const disabledReason = needNode ? "請先安裝上方的 Node.js" : needClaude ? "請先安裝 Claude Code" : null;
  const ver = ok ? formatVersion(t.version) : null;
  const firstCmd = t.install.find((i) => i.command)?.command ?? null;
  const subPath = ok ? (t.path ?? t.detail ?? "已於系統環境偵測") : (firstCmd ?? "尚未安裝");

  const canWireMcp = ok && linkedMcp && (linkedMcp.state === "missing" || linkedMcp.state === "other");
  const isWiring = !!linkedMcp && (mcpBusy === linkedMcp.id || mcpBusy === "all");

  return (
    <div className={`mcp-row tool-row${ok ? " is-ok" : ""}`} data-tool={t.id}>
      <div className="mcp-who">
        <b>
          {t.name}
          {ver ? <span className="tool-ver n">{ver}</span> : null}
        </b>
        <span className="code">{subPath}</span>
      </div>
      <div className="mcp-st">
        {ok ? (
          <span className="st ok">已就緒</span>
        ) : running ? (
          <span className="st unk">安裝中…</span>
        ) : t.installed_after_start ? (
          <span className="st off">待套用路徑</span>
        ) : (
          <span className="st none">未安裝</span>
        )}
        <small>
          {ok ? (
            <>
              {t.path && t.detail ? `${t.detail} · ` : ""}
              {uses.length ? `用在：${uses.join("；")}。` : "已就緒，可直接使用。"}
              {linkedMcp?.state === "connected" ? "（已接通 OmniAPI MCP）" : ""}
            </>
          ) : t.installed_after_start ? (
            <>
              已在系統中偵測到新安裝的路徑，套用後即可免重啟啟用。
            </>
          ) : (
            <>
              <b>{t.affects}</b>。
              {disabledReason ? ` ${disabledReason}。` : act?.note ? ` ${act.note}。` : ""}
              {t.source ? (
                <>
                  {" "}
                  <a className="lnk" href={t.source} target="_blank" rel="noreferrer">
                    官方說明 ↗
                  </a>
                </>
              ) : null}
            </>
          )}
        </small>
      </div>
      <div className="mcp-act">
        {ok ? (
          canWireMcp ? (
            <button
              type="button"
              className="btn"
              disabled={!!mcpBusy}
              title="已偵測到本機 CLI，順手寫入 OmniAPI MCP 設定"
              onClick={() => void connectMcpClient(linkedMcp.id, linkedMcp.name)}
            >
              {isWiring ? "寫入中…" : "順手接上 MCP"}
            </button>
          ) : (
            <span className="tool-ready">{linkedMcp?.state === "connected" ? "已就緒・已接線" : "免設定可用"}</span>
          )
        ) : t.installed_after_start ? (
          <button type="button" className="btn solid" onClick={() => void syncExternalToolsPath()}>
            立即套用路徑
          </button>
        ) : act ? (
          <button
            type="button"
            className="btn solid"
            disabled={running || !!disabledReason}
            title={disabledReason ?? act.note ?? undefined}
            onClick={() => void installExternalTool(t.id, t.name)}
          >
            {running ? "正在安裝…" : act.label}
          </button>
        ) : t.source ? (
          <a className="btn" href={t.source} target="_blank" rel="noreferrer">
            官方說明
          </a>
        ) : null}
      </div>
      {(!ok && job && (job.state === "running" || job.state === "error" || job.state === "launched")) || (!ok && !t.installed_after_start && t.install.length > 0) ? (
        <div className="tool-extra">
          {!ok && job && (job.state === "running" || job.state === "error" || job.state === "launched") ? (
            <div className={`tl-job ${job.state}`} role="status">
              <span>{job.message}</span>
              {job.log_tail ? <pre className="tl-log">{job.log_tail}</pre> : null}
            </div>
          ) : null}
          {!ok && !t.installed_after_start && t.install.length > 0 ? (
            <details className="tl-manual">
              <summary>查看手動安裝指令</summary>
              <span className="inst">
                {t.install.map((i, k) => (
                  <span key={k}>
                    {i.command ? <span className="code">{i.command}</span> : <span>{i.method === "download" ? "從官網下載" : i.method}</span>}
                    {i.note ? <small>（{i.note}）</small> : null}
                  </span>
                ))}
              </span>
            </details>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

function CompactToolRow({
  t,
  job,
  nodeFound,
  claudeFound,
}: {
  t: ExternalTool;
  job?: ToolInstallJob;
  nodeFound: boolean;
  claudeFound: boolean;
}) {
  const ok = t.found;
  const uses = t.features.map((f) => FEATURE[f]).filter(Boolean);
  const act = t.install_action;
  const running = job?.state === "running";
  const needNode = !!act?.requires_node && !nodeFound;
  const needClaude = t.id === "claude_login" && !claudeFound;
  const disabledReason = needNode ? "請先安裝上方的 Node.js" : needClaude ? "請先安裝 Claude Code" : null;

  return (
    <div className={`tl ${ok ? "ok" : "miss"}`}>
      <span className="mark">{ok ? "有" : "無"}</span>
      <div>
        <b>
          {t.name}
          {ok && t.detail ? <small>{t.detail}</small> : null}
        </b>
        {ok ? (
          <div className="what">{uses.length ? `用在：${uses.join("；")}。` : null}</div>
        ) : (
          <div className="what">
            <b>{t.affects}</b>。
            {t.installed_after_start ? (
              <div className="tl-acts">
                <span>已在系統中偵測到新安裝的路徑：</span>
                <button type="button" className="btn solid" onClick={() => void syncExternalToolsPath()}>
                  立即套用環境路徑（免重啟）
                </button>
              </div>
            ) : (
              <>
                {act ? (
                  <div className="tl-acts">
                    <button
                      type="button"
                      className="btn solid"
                      disabled={running || !!disabledReason}
                      title={disabledReason ?? act.note ?? undefined}
                      onClick={() => void installExternalTool(t.id, t.name)}
                    >
                      {running ? "正在安裝…" : act.label}
                    </button>
                    {disabledReason ? <span className="tl-note">{disabledReason}</span> : act.note ? <span className="tl-note">{act.note}</span> : null}
                    {t.source ? (
                      <a className="lnk" href={t.source} target="_blank" rel="noreferrer">
                        官方說明
                      </a>
                    ) : null}
                  </div>
                ) : null}
                {job && (job.state === "running" || job.state === "error" || job.state === "launched") ? (
                  <div className={`tl-job ${job.state}`} role="status">
                    <span>{job.message}</span>
                    {job.log_tail ? <pre className="tl-log">{job.log_tail}</pre> : null}
                  </div>
                ) : null}
                {t.install.length ? (
                  <details className="tl-manual">
                    <summary>查看手動安裝指令</summary>
                    <span className="inst">
                      {t.install.map((i, k) => (
                        <span key={k}>
                          {i.command ? <span className="code">{i.command}</span> : <span>{i.method === "download" ? "從官網下載" : i.method}</span>}
                          {i.note ? <small>（{i.note}）</small> : null}
                        </span>
                      ))}
                    </span>
                  </details>
                ) : null}
              </>
            )}
          </div>
        )}
      </div>
      <span className="r" title={t.version ?? undefined}>
        {ok ? (formatVersion(t.version) ?? "找到") : running ? "安裝中…" : t.installed_after_start ? "待套用" : "沒找到"}
      </span>
    </div>
  );
}

export default function ToolsList({ data, compact = false }: { data: ToolsResponse; compact?: boolean }) {
  const jobs = useSettings((s) => s.toolJobs);
  const toolsBusy = useSettings((s) => s.toolsBusy);
  const mcpClients = useSettings((s) => s.mcpClients);
  const nodeFound = !!data.tools.find((x) => x.id === "node")?.found;
  const claudeFound = !!data.tools.find((x) => x.id === "claude_code")?.found;

  if (compact) {
    return (
      <div className="tools">
        {data.tools.map((t) => (
          <CompactToolRow key={t.id} t={t} job={jobs[t.id]} nodeFound={nodeFound} claudeFound={claudeFound} />
        ))}
      </div>
    );
  }

  const mcpById = new Map<string, McpClientItem>();
  for (const c of mcpClients?.clients ?? []) mcpById.set(c.id, c);
  const miss = data.summary.missing;

  return (
    <div className="cmc tools-hub" id="local-tools">
      <div className="mcp-hd">
        <div>
          <h5>
            ① 必備與派工引擎
            <small>TOOLS</small>
          </h5>
          <p>
            OmniAPI 本機呼叫的影音與派工 CLI；少了不會壞，只是對應功能暫時用不了。支援免管理員優先代裝，裝完免重啟生效，派工 CLI 裝好也能順手接上 MCP。
          </p>
        </div>
        <div className="tools-hd-acts">
          {miss === 0 ? (
            <span className="done-stamp solid">
              全部 <span className="n">{data.summary.found}</span> 項已就緒
            </span>
          ) : (
            <span className="tools-sum">
              已就緒 <b className="n">{data.summary.found}</b> · 未安裝 <b className="n">{miss}</b>
            </span>
          )}
          <button type="button" className="btn soft" onClick={() => void loadTools(true)} disabled={toolsBusy}>
            {toolsBusy ? "偵測中…" : "重新偵測"}
          </button>
        </div>
      </div>
      <div className="mcp-list" role="list" aria-label="必備與派工引擎清單">
        {data.tools.map((t) => (
          <HubToolRow key={t.id} t={t} job={jobs[t.id]} nodeFound={nodeFound} claudeFound={claudeFound} linkedMcp={mcpById.get(t.id)} />
        ))}
      </div>
      <div className="tools-foot">
        <span>上次偵測 {hhmm(data.checked_at)}</span>
      </div>
    </div>
  );
}

/** Claude Code 已登入（有 CLI 也有登入憑證）：引導頁「不填 key 也能做的事」那張卡只在這時出現 */
export const claudeLoggedIn = (d: ToolsResponse | null): boolean =>
  !!d && !!d.tools.find((t) => t.id === "claude_code")?.found && !!d.tools.find((t) => t.id === "claude_login")?.found;
