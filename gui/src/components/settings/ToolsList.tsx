import type { ExternalTool, ToolInstallJob, ToolsResponse } from "@/api/types";
import { installExternalTool, syncExternalToolsPath, useSettings } from "@/store/settings";

/* 這台電腦上的外部工具（GET /api/tools）：有／無、偵測到什麼、少了會怎樣、一鍵代裝與手動指令。 */

const FEATURE: Record<string, string> = {
  "dispatch.search": "派工時讓 agent 上網搜尋（搜尋工具用 npx 啟動）",
  "speech.gemini_mp3": "把 Gemini 的語音轉成 MP3",
  "video.poster": "抽取短片第一格封面縮圖",
  "dispatch.claude": "派工給 Claude Code（Claude、DeepSeek、MiniMax、Moonshot、Z.ai、OpenRouter 的模型走它）",
  "dispatch.claude_subscription": "用訂閱派工給 Claude Code，不需要 API key",
  "dispatch.codex": "派工給 Codex（OpenAI 的模型）",
  "dispatch.gemini": "派工給 Gemini CLI（Gemini 的模型）",
};

function ToolRow({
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
        {ok ? (t.version && t.version.length <= 12 ? t.version.replace(/^v?/, "v") : "找到") : running ? "安裝中…" : t.installed_after_start ? "待套用" : "沒找到"}
      </span>
    </div>
  );
}

export default function ToolsList({ data }: { data: ToolsResponse }) {
  const jobs = useSettings((s) => s.toolJobs);
  const nodeFound = !!data.tools.find((x) => x.id === "node")?.found;
  const claudeFound = !!data.tools.find((x) => x.id === "claude_code")?.found;
  return (
    <div className="tools">
      {data.tools.map((t) => (
        <ToolRow key={t.id} t={t} job={jobs[t.id]} nodeFound={nodeFound} claudeFound={claudeFound} />
      ))}
    </div>
  );
}

/** Claude Code 已登入（有 CLI 也有登入憑證）：引導頁「不填 key 也能做的事」那張卡只在這時出現 */
export const claudeLoggedIn = (d: ToolsResponse | null): boolean =>
  !!d && !!d.tools.find((t) => t.id === "claude_code")?.found && !!d.tools.find((t) => t.id === "claude_login")?.found;
