import { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { Link, useNavigate } from "react-router-dom";
import { api } from "@/api/client";
import type { CallRow } from "@/api/types";
import { EstMark } from "@/components/EstMark";
import Markdown from "@/components/chat/Markdown";
import { TOOL_ZH, sourceZh } from "@/components/works/wall";
import { dts, dur, usd } from "@/lib/format";
import { useLockScroll } from "@/lib/rwd";
import { loadChats } from "@/store/chat";

export const ALL_TOOL_ZH: Record<string, string> = {
  complete_text: "文字呼叫",
  chat: "聊天",
  ...TOOL_ZH,
};

export const CALL_STATUS_ZH: Record<string, string> = {
  ok: "完成",
  error: "失敗",
  running: "進行中",
  started: "進行中",
  ticket: "背景進行",
  cancelled: "中止",
  unsettled: "費用不明",
};

function textOf(content: unknown): string {
  if (typeof content === "string") return content;
  if (Array.isArray(content)) {
    return content
      .map((p) => {
        if (typeof p === "string") return p;
        if (p && typeof p === "object") {
          const obj = p as Record<string, unknown>;
          if (typeof obj.text === "string") return obj.text;
          if (obj.type === "image_url") return "[附圖]";
        }
        return "";
      })
      .filter(Boolean)
      .join("\n");
  }
  return content == null ? "" : String(content);
}

const ROLE_ZH: Record<string, string> = {
  system: "系統指令",
  developer: "系統指令",
  user: "提問",
  assistant: "回覆",
  tool: "工具回傳",
};

function fmtDur(ms: number | null | undefined): string {
  if (ms == null) return "—";
  if (ms < 1000) return `${ms} ms`;
  return dur(ms / 1000);
}

function CopyBtn({ text, label = "複製" }: { text: string; label?: string }) {
  const [done, setDone] = useState(false);
  const copy = () => {
    void navigator.clipboard.writeText(text).then(() => {
      setDone(true);
      window.setTimeout(() => setDone(false), 1800);
    });
  };
  return (
    <button type="button" className="ci-cbtn" onClick={copy}>
      {done ? "已複製" : label}
    </button>
  );
}

export interface CallDrawerProps {
  callId: string | null;
  onClose: () => void;
}

export default function CallDrawer({ callId, onClose }: CallDrawerProps) {
  const open = callId !== null;
  const navigate = useNavigate();
  const [row, setRow] = useState<CallRow | null>(null);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [rawReply, setRawReply] = useState(false);
  const [continuing, setContinuing] = useState(false);
  const [contErr, setContErr] = useState<string | null>(null);

  useLockScroll(open);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  useEffect(() => {
    if (!callId) {
      setRow(null);
      setErr(null);
      setContErr(null);
      setRawReply(false);
      return;
    }
    let alive = true;
    setLoading(true);
    setErr(null);
    setContErr(null);
    setRawReply(false);
    api
      .call(callId)
      .then((data) => {
        if (!alive) return;
        setRow(data);
        setLoading(false);
      })
      .catch((e: unknown) => {
        if (!alive) return;
        setErr(e instanceof Error ? e.message : String(e));
        setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [callId]);

  if (!open) return null;

  const args = row && row.args && typeof row.args === "object" ? (row.args as Record<string, unknown>) : null;
  const resultObj = row && row.result && typeof row.result === "object" ? (row.result as Record<string, unknown>) : null;
  const resultStr = row && typeof row.result === "string" ? row.result : null;

  const systemText = args && typeof args.system === "string" && args.system.trim() ? args.system : null;
  const rawMessages = args && Array.isArray(args.messages) ? (args.messages as Record<string, unknown>[]) : null;
  const promptText =
    args && typeof args.prompt === "string" && args.prompt.trim()
      ? args.prompt
      : args && typeof args.text === "string" && args.text.trim()
        ? args.text
        : args && typeof args.lyrics === "string" && args.lyrics.trim()
          ? args.lyrics
          : null;

  const reasoningText = resultObj && typeof resultObj.reasoning === "string" && resultObj.reasoning.trim() ? resultObj.reasoning : null;
  const replyText =
    (resultObj && typeof resultObj.text === "string" && resultObj.text) ||
    (resultObj && typeof resultObj.transcript === "string" && resultObj.transcript) ||
    (resultObj && typeof resultObj.lyrics === "string" && resultObj.lyrics) ||
    resultStr ||
    null;

  const usage = row?.usage && typeof row.usage === "object" ? (row.usage as Record<string, unknown>) : null;
  const inTok = typeof usage?.prompt_tokens === "number" ? usage.prompt_tokens : typeof usage?.input_tokens === "number" ? usage.input_tokens : null;
  const outTok = typeof usage?.completion_tokens === "number" ? usage.completion_tokens : typeof usage?.output_tokens === "number" ? usage.output_tokens : null;
  const cacheTok =
    typeof usage?.cached_tokens === "number"
      ? usage.cached_tokens
      : typeof usage?.prompt_cache_hit_tokens === "number"
        ? usage.prompt_cache_hit_tokens
        : null;

  const canContinue = !!row && row.tool === "complete_text" && !!(promptText || (rawMessages && rawMessages.length) || replyText);
  const artifacts = row?.artifact_ids ?? [];

  const handleContinue = async () => {
    if (!row || continuing) return;
    setContinuing(true);
    setContErr(null);
    try {
      const conv = await api.continueCallInChat(row.id);
      void loadChats();
      onClose();
      navigate(`/chat/${encodeURIComponent(conv.id)}`);
    } catch (e: unknown) {
      setContErr(e instanceof Error ? e.message : String(e));
    } finally {
      setContinuing(false);
    }
  };

  const jsonDump = row ? JSON.stringify({ args: row.args ?? null, result: row.result ?? null }, null, 2) : "";

  return createPortal(
    <>
      <div className="ci-veil" onClick={onClose} aria-hidden="true" />
      <aside className="ci-drawer" role="dialog" aria-modal="true" aria-label="呼叫紀錄詳情">
        <header className="ci-head">
          <div className="ci-head-top">
            <div className="ci-head-title">
              <span className="ci-tool-tag">{row ? ALL_TOOL_ZH[row.tool] ?? row.tool : "讀取中"}</span>
              {row ? (
                <span className={`rg-s${row.status === "ok" ? "" : " bad"}`}>{CALL_STATUS_ZH[row.status] ?? row.status}</span>
              ) : null}
              {row?.model ? <span className="code ci-model">{row.model}</span> : null}
            </div>
            <button type="button" className="ci-close" onClick={onClose} aria-label="關閉詳情">
              關閉 ×
            </button>
          </div>

          {row ? (
            <>
              <dl className="ci-meta">
                <div>
                  <dt>時間</dt>
                  <dd className="n">{dts(row.ts)}</dd>
                </div>
                <div>
                  <dt>來源</dt>
                  <dd>{sourceZh(row.source)}</dd>
                </div>
                <div>
                  <dt>耗時</dt>
                  <dd className="n">{fmtDur(row.duration_ms)}</dd>
                </div>
                <div>
                  <dt>費用</dt>
                  <dd className="n">
                    {row.cost_usd != null ? (
                      <>
                        {usd(row.cost_usd)}
                        <EstMark x={row} />
                      </>
                    ) : (
                      <span className="nil">{row.status === "unsettled" ? "費用不明" : "未回報"}</span>
                    )}
                  </dd>
                </div>
                {inTok != null || outTok != null ? (
                  <div>
                    <dt>用量</dt>
                    <dd className="n">
                      輸入 {(inTok ?? 0).toLocaleString()} · 輸出 {(outTok ?? 0).toLocaleString()}
                      {cacheTok ? ` · 快取 ${cacheTok.toLocaleString()}` : ""}
                    </dd>
                  </div>
                ) : null}
              </dl>

              <div className="ci-acts">
                {canContinue ? (
                  <button type="button" className="btn solid" disabled={continuing} onClick={() => void handleContinue()}>
                    {continuing ? "正在建立對話…" : "帶入聊天續問 →"}
                  </button>
                ) : null}
                {row.conversation_id ? (
                  <Link className="btn" to={`/chat/${encodeURIComponent(row.conversation_id)}`} onClick={onClose}>
                    前往原對話 →
                  </Link>
                ) : null}
                {artifacts.length ? (
                  <Link className="btn" to={`/works/${encodeURIComponent(artifacts[0])}`} onClick={onClose}>
                    {artifacts.length > 1 ? `在作品牆看（共 ${artifacts.length} 件）→` : "在作品牆檢視 →"}
                  </Link>
                ) : null}
                {replyText ? <CopyBtn text={replyText} label="複製回覆" /> : promptText ? <CopyBtn text={promptText} label="複製提問" /> : null}
              </div>
              {contErr ? (
                <div className="warn" style={{ marginTop: 8 }}>
                  <b>無法帶入聊天</b>：{contErr}
                </div>
              ) : null}
            </>
          ) : null}
        </header>

        <div className="ci-body">
          {loading ? (
            <div className="def">正在讀取這筆呼叫的完整內容…</div>
          ) : err ? (
            <div className="warn">
              <b>讀不到呼叫詳情</b>：{err}
            </div>
          ) : row ? (
            <>
              {row.error ? (
                <div className="warn">
                  <b>錯誤訊息</b>：{row.error}
                </div>
              ) : null}

              {systemText ? (
                <details className="ci-sec" open={systemText.length <= 300}>
                  <summary className="ci-sec-h">
                    <span>系統指令（System）</span>
                    <span className="ci-sec-meta n">{systemText.length.toLocaleString()} 字</span>
                  </summary>
                  <div className="ci-sec-tools">
                    <CopyBtn text={systemText} label="複製系統指令" />
                  </div>
                  <pre className="ci-raw">{systemText}</pre>
                </details>
              ) : null}

              {rawMessages && rawMessages.length ? (
                <section className="ci-sec">
                  <div className="ci-sec-h">
                    <span>輸入對話（Messages）</span>
                    <span className="ci-sec-meta n">{rawMessages.length} 則</span>
                  </div>
                  <div className="ci-msgs">
                    {rawMessages.map((m, idx) => {
                      const role = String(m.role ?? "user").toLowerCase();
                      const body = textOf(m.content);
                      return (
                        <div key={idx} className="ci-msg">
                          <div className="ci-msg-role">
                            <span>{ROLE_ZH[role] ?? role}</span>
                            {body ? <CopyBtn text={body} /> : null}
                          </div>
                          <div className="ci-prose">{body || "（無文字內容）"}</div>
                        </div>
                      );
                    })}
                  </div>
                </section>
              ) : promptText ? (
                <section className="ci-sec">
                  <div className="ci-sec-h">
                    <span>提問內容（Prompt）</span>
                    <div className="ci-sec-r">
                      <span className="ci-sec-meta n">{promptText.length.toLocaleString()} 字</span>
                      <CopyBtn text={promptText} label="複製提問" />
                    </div>
                  </div>
                  <div className="ci-prose">{promptText}</div>
                </section>
              ) : null}

              {reasoningText ? (
                <details className="ci-sec">
                  <summary className="ci-sec-h">
                    <span>思考過程（Reasoning）</span>
                    <span className="ci-sec-meta n">{reasoningText.length.toLocaleString()} 字</span>
                  </summary>
                  <div className="ci-sec-tools">
                    <CopyBtn text={reasoningText} label="複製思考過程" />
                  </div>
                  <div className="ci-prose ci-think">{reasoningText}</div>
                </details>
              ) : null}

              {replyText ? (
                <section className="ci-sec">
                  <div className="ci-sec-h">
                    <span>模型回覆</span>
                    <div className="ci-sec-r">
                      <span className="ci-sec-meta n">{replyText.length.toLocaleString()} 字</span>
                      <div className="ci-seg" role="group" aria-label="檢視方式">
                        <button type="button" aria-pressed={!rawReply} onClick={() => setRawReply(false)}>
                          排版
                        </button>
                        <button type="button" aria-pressed={rawReply} onClick={() => setRawReply(true)}>
                          原文
                        </button>
                      </div>
                      <CopyBtn text={replyText} label="複製回覆" />
                    </div>
                  </div>
                  {rawReply ? <pre className="ci-raw">{replyText}</pre> : <Markdown text={replyText} className="ci-md" />}
                </section>
              ) : null}

              <details className="ci-sec">
                <summary className="ci-sec-h">
                  <span>完整參數與原始回傳（JSON）</span>
                  <span className="ci-sec-meta code">{row.id}</span>
                </summary>
                <div className="ci-sec-tools">
                  <CopyBtn text={jsonDump} label="複製 JSON" />
                </div>
                <pre className="ci-raw ci-json">{jsonDump}</pre>
              </details>
            </>
          ) : null}
        </div>
      </aside>
    </>,
    document.body,
  );
}
