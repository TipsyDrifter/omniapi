import { useEffect, useLayoutEffect, useMemo, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { ApiError, api } from "@/api/client";
import type { ChatMessage, HarnessesResponse, ModelEntry, ModelsResponse, ReasoningEffort } from "@/api/types";
import { ChannelSwitch } from "@/components/ModelCard";
import { canonicalKeyOf } from "@/components/ModelFilterBar";
import { SendKeyCap, SendKeyOptions } from "@/components/SendKeyMenu";
import { AttachNotes, AttachPicker, AttachTray, useAttachments } from "@/components/chat/attachments";
import { capsOf } from "@/components/chat/files";
import { UserMessage } from "@/components/chat/Message";
import { resolveChatModel, toSel, useModels as useChatModels } from "@/components/chat/useModels";
import { CwdPicker } from "@/components/dispatch/CwdPicker";
import { HarnessPicker } from "@/components/dispatch/HarnessPicker";
import { ModelPicker } from "@/components/dispatch/ModelPicker";
import { Permissions } from "@/components/dispatch/Permissions";
import {
  applyQuery,
  buildSpec,
  claudeEndpoint,
  effectiveAutoHarness,
  flattenModels,
  fmtPricing,
  harnessBlock,
  hasSavedDraft,
  indexModels,
  loadDraft,
  modelSelOf,
  providerOf,
  resolveModel,
  routeHarness,
  saveDraft,
  type Draft,
} from "@/components/dispatch/draft";
import { EFFORT_INFO, effortsOf } from "@/lib/catalog";
import { harnessName, shortCwd } from "@/lib/format";
import { channelLabel, cleanModelName, isNonInteractiveVariant } from "@/lib/modelDisplay";
import { isSendKey, sendKeyName, useSendKey } from "@/lib/sendKey";
import { createChat, localMessage } from "@/store/chat";
import { recordRecentModel, useSettings } from "@/store/settings";

const HOME_MODE_KEY = "omniapi.homeMode";
export type StartMode = "chat" | "dispatch";
type OpenPop = null | "model" | "effort" | "attach" | "system" | "cwd" | "engine" | "title" | "key";

const errMsg = (e: unknown) => (e instanceof ApiError || e instanceof Error ? e.message : String(e));

function readHomeMode(): StartMode {
  try {
    return localStorage.getItem(HOME_MODE_KEY) === "dispatch" ? "dispatch" : "chat";
  } catch {
    return "chat";
  }
}

function saveHomeMode(m: StartMode): void {
  try {
    localStorage.setItem(HOME_MODE_KEY, m);
  } catch {
    /* ignore */
  }
}

export interface StartComposerProps {
  /** 指定固定模式時（如聊天頁內「新聊天」或派工頁內「新派工」）隱藏模式切換列；省略則為首頁雙模式自由切換 */
  fixedMode?: StartMode;
}

/* 統一置中起手對話框（首頁 `/`、聊天頁 `/chat` 原地新聊天、派工頁 `/dispatch?new=1` 原地新派工共用單一輪子）。
   · 聊天模式：零必填欄位，支援多檔拖放與貼上、雙層模型名片＋旁路通道、思考強度與系統提示詞。
   · 派工模式：同一卡片展開工作目錄與精簡執行器／權限列（孔版露出半圓打孔撕線），送出直達工單現場。 */
export default function StartComposer({ fixedMode }: StartComposerProps) {
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();

  const initialMode = (): StartMode => {
    if (fixedMode) return fixedMode;
    const qm = params.get("mode");
    if (qm === "dispatch" || qm === "chat") return qm;
    if (params.has("cwd")) return "dispatch";
    return readHomeMode();
  };

  const [mode, setModeState] = useState<StartMode>(initialMode);
  const activeMode: StartMode = fixedMode ?? mode;
  const [pop, setPop] = useState<OpenPop>(null);
  const cardRef = useRef<HTMLDivElement>(null);
  const taRef = useRef<HTMLTextAreaElement>(null);
  const [sendKey] = useSendKey();

  const setMode = (next: StartMode) => {
    if (fixedMode) return;
    setModeState(next);
    saveHomeMode(next);
    setPop(null);
    requestAnimationFrame(() => taRef.current?.focus());
  };

  /* ---------------- 聊天側狀態 ---------------- */
  const defChat = useSettings((s) => s.settings?.defaults.chat.model ?? null);
  const [chatPicked, setChatModel] = useState<string | null>(null);
  const [chatEffort, setChatEffort] = useState("");
  const [chatSystem, setChatSystem] = useState("");
  const [chatText, setChatText] = useState("");
  const [chatLongtail, setChatLongtail] = useState(false);
  const [chatBusy, setChatBusy] = useState(false);
  const [chatErr, setChatErr] = useState<string | null>(null);
  const [chatPending, setChatPending] = useState<ChatMessage | null>(null);

  const chatModel = chatPicked ?? defChat ?? "cheap";
  const cm = useChatModels();
  const chatRes = resolveChatModel(chatModel, cm);
  const chatCaps = capsOf(chatRes.entry, !!cm.data);
  const chatEfforts = effortsOf(chatRes.entry);
  const activeChatEffort = chatEffort && chatEfforts.includes(chatEffort) ? chatEffort : "";
  const attach = useAttachments({ caps: chatCaps });

  const chatChannels = useMemo(() => {
    const entry = chatRes.entry;
    if (!entry) return [];
    const targetKey = canonicalKeyOf(entry);
    const seen = new Set<string>();
    const out = cm.list
      .filter(
        (x) =>
          !isNonInteractiveVariant(x.id) &&
          canonicalKeyOf(x) === targetKey &&
          x.online !== false &&
          (Boolean(x.via_pass) || (cm.data?.providers?.[x.provider]?.configured ?? true) !== false),
      )
      .sort((a, b) => (a.provider !== "openrouter" ? -1 : 1) - (b.provider !== "openrouter" ? -1 : 1))
      .filter((x) => {
        if (seen.has(x.provider)) return false;
        seen.add(x.provider);
        return true;
      });
    return out.length >= 2 ? out : [];
  }, [chatRes.entry, cm.list, cm.data]);

  /* ---------------- 派工側狀態 ---------------- */
  const [d, setD] = useState<Draft>(() => ({ ...applyQuery(loadDraft(), params), toolbox: true }));
  const setDraftPatch = (patch: Partial<Draft>) => setD((o) => ({ ...o, ...patch, toolbox: true }));

  const useDefaultDp = useRef(!hasSavedDraft() && !params.get("model"));
  const initialDpModel = useRef(d.model);
  const defDispatch = useSettings((s) => s.settings?.defaults.dispatch?.model ?? null);
  useEffect(() => {
    if (!useDefaultDp.current || !defDispatch) return;
    useDefaultDp.current = false;
    setD((o) => (o.model === initialDpModel.current ? { ...o, model: modelSelOf(defDispatch), toolbox: true } : o));
  }, [defDispatch]);

  useEffect(() => {
    if (params.has("cwd") || params.has("model") || params.has("prompt") || params.has("mode")) {
      const pPrompt = params.get("prompt");
      if (pPrompt && (fixedMode === "chat" || (!fixedMode && params.get("mode") === "chat"))) {
        setChatText(pPrompt);
      }
      const rest = new URLSearchParams(params);
      ["cwd", "model", "prompt", "mode"].forEach((k) => rest.delete(k));
      if (fixedMode === "dispatch" && !rest.has("new")) rest.set("new", "1");
      setParams(rest, { replace: true });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => saveDraft(d), [d]);

  const [dpModels, setDpModels] = useState<ModelsResponse | null>(null);
  const [dpModelsErr, setDpModelsErr] = useState<string | null>(null);
  const [hs, setHs] = useState<HarnessesResponse | null>(null);
  const [hsErr, setHsErr] = useState<string | null>(null);
  const toolJobs = useSettings((s) => s.toolJobs);
  const doneToolsSig = useMemo(
    () =>
      Object.values(toolJobs)
        .filter((j) => j.state === "done")
        .map((j) => `${j.tool_id}:${j.finished_at ?? ""}`)
        .join("|"),
    [toolJobs],
  );
  useEffect(() => {
    api.models().then(setDpModels).catch((e) => setDpModelsErr(errMsg(e)));
  }, []);
  useEffect(() => {
    api.harnesses().then(setHs).catch((e) => setHsErr(errMsg(e)));
  }, [doneToolsSig]);

  useEffect(() => {
    if (hs && !hs.replay && d.harness === "replay") setDraftPatch({ harness: "auto" });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hs, d.harness]);

  const dpList = useMemo(() => flattenModels(dpModels), [dpModels]);
  const dpIdx = useMemo(() => indexModels(dpList), [dpList]);
  const dpResolved = resolveModel(d.model, dpModels?.tiers ?? {}, dpIdx);
  const replay = d.harness === "replay";
  const nativeAuto = routeHarness(dpResolved.id, dpResolved.entry);
  const resolvedAuto = effectiveAutoHarness(nativeAuto, hs);
  const effHarness = replay ? "replay" : d.harness === "auto" ? resolvedAuto.harness : d.harness;
  const dpProvider = replay ? null : providerOf(dpResolved.id, dpResolved.entry);

  useEffect(() => {
    if (d.harness === "auto" || d.harness === "replay") return;
    if (d.harness === "claude") {
      const canUseClaude =
        dpProvider === "openrouter" ||
        dpProvider === "anthropic" ||
        dpProvider === "deepseek" ||
        dpProvider === "minimax" ||
        dpProvider === "moonshot" ||
        dpProvider === "zai" ||
        dpProvider === "qwen";
      if (!canUseClaude) setDraftPatch({ harness: "auto" });
      return;
    }
    if (nativeAuto && d.harness !== nativeAuto) {
      setDraftPatch({ harness: "auto" });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [nativeAuto, dpProvider]);

  const openrouterTwin = useMemo(() => {
    const entry = dpResolved.entry;
    if (!entry || entry.provider === "openrouter") return null;
    const key = canonicalKeyOf(entry);
    const orConfigured = (dpModels?.providers?.openrouter?.configured ?? false) || Boolean(dpModels?.pass?.usable?.dispatch);
    if (!orConfigured) return null;
    return dpList.find((m) => m.provider === "openrouter" && m.online !== false && canonicalKeyOf(m) === key) ?? null;
  }, [dpResolved.entry, dpList, dpModels]);

  const dpChannels = useMemo(() => {
    const entry = dpResolved.entry;
    if (!entry || replay) return [];
    const targetKey = canonicalKeyOf(entry);
    const passDp = Boolean(dpModels?.pass?.usable?.dispatch);
    const seen = new Set<string>();
    const out = dpList
      .filter(
        (x) =>
          !isNonInteractiveVariant(x.id) &&
          canonicalKeyOf(x) === targetKey &&
          x.online !== false &&
          ((dpModels?.providers?.[x.provider]?.configured ?? true) !== false || (Boolean(x.via_pass) && passDp)),
      )
      .sort((a, b) => (a.provider !== "openrouter" ? -1 : 1) - (b.provider !== "openrouter" ? -1 : 1))
      .filter((x) => {
        if (seen.has(x.provider)) return false;
        seen.add(x.provider);
        return true;
      });
    return out.length >= 2 ? out : [];
  }, [dpResolved.entry, dpList, dpModels, replay]);

  const dpEffortOptions = useMemo(
    () => (!replay && (effHarness === "claude" || effHarness === "codex") ? effortsOf(dpResolved.entry) : []),
    [replay, effHarness, dpResolved.entry],
  );
  const activeDpEffort = d.effort && dpEffortOptions.includes(d.effort) ? d.effort : "";

  const endpoint = effHarness === "claude" ? claudeEndpoint(dpProvider, d.auth) : null;
  const endpointOff =
    endpoint && !hs?.claude?.via_pass && hs?.claude?.endpoints && hs.claude.endpoints[endpoint] === false ? endpoint : null;
  const hBlocked = !replay ? harnessBlock(effHarness, hs) : null;

  const [dpBusy, setDpBusy] = useState(false);
  const [dpErr, setDpErr] = useState<string | null>(null);

  /* ---------------- 彈窗點擊外部與 Esc 關閉 ---------------- */
  useEffect(() => {
    if (!pop) return;
    const onDown = (e: MouseEvent) => {
      if ((e.target as HTMLElement | null)?.closest?.(".mc-chanpop")) return;
      if (cardRef.current && !cardRef.current.contains(e.target as Node)) setPop(null);
    };
    const onEsc = (e: globalThis.KeyboardEvent) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        setPop(null);
      }
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onEsc);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onEsc);
    };
  }, [pop]);

  const activeText = activeMode === "chat" ? chatText : d.prompt;
  useLayoutEffect(() => {
    const el = taRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(Math.max(el.scrollHeight, 108), 280)}px`;
  }, [activeText, activeMode]);

  /* ---------------- 送出處理 ---------------- */
  const chatCanSend = !chatBusy && !attach.why && (chatText.trim().length > 0 || attach.ready.length > 0);
  const dpCanSend = !dpBusy && d.prompt.trim().length > 0;

  const submitChat = async () => {
    if (!chatCanSend) return;
    setChatBusy(true);
    setChatErr(null);
    const trimmed = chatText.trim();
    const readyAtt = attach.ready;
    setChatPending(localMessage("", trimmed, readyAtt));
    try {
      const id = await createChat({
        model: chatModel,
        system: chatSystem.trim() || undefined,
        message: trimmed,
        attachments: readyAtt,
        params: activeChatEffort ? { reasoning_effort: activeChatEffort as ReasoningEffort } : undefined,
      });
      setChatText("");
      attach.clear();
      navigate("/chat/" + encodeURIComponent(id), { replace: fixedMode === "chat" });
    } catch (e) {
      setChatPending(null);
      setChatErr(errMsg(e));
      setChatBusy(false);
    }
  };

  const submitDispatch = async () => {
    if (!dpCanSend) return;
    setDpBusy(true);
    setDpErr(null);
    try {
      const r = await api.startRun(buildSpec(d, { harness: effHarness, provider: dpProvider, effort: activeDpEffort || null }));
      saveDraft({ ...d, toolbox: true, prompt: "", title: "", yolo: false, auth: "subscription" });
      navigate("/runs/" + encodeURIComponent(r.run_id));
    } catch (e) {
      setDpErr(errMsg(e));
      setDpBusy(false);
    }
  };

  const onFormSubmit = (e: FormEvent) => {
    e.preventDefault();
    if (activeMode === "chat") void submitChat();
    else void submitDispatch();
  };

  const onTaKey = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (isSendKey(e)) {
      e.preventDefault();
      if (activeMode === "chat") void submitChat();
      else void submitDispatch();
    }
  };

  const togglePop = (p: Exclude<OpenPop, null>) => setPop((o) => (o === p ? null : p));

  if (activeMode === "chat" && chatPending) {
    return (
      <div className="sc-pending">
        <UserMessage msg={chatPending} />
      </div>
    );
  }

  /* ---------------- 雙層模型名片顯示字串 ---------------- */
  const curEntry: ModelEntry | null = activeMode === "chat" ? chatRes.entry : dpResolved.entry;
  const curId: string | null = activeMode === "chat" ? chatRes.id : dpResolved.id;
  const curProviders = activeMode === "chat" ? cm.data?.providers : dpModels?.providers;
  const curModelName =
    activeMode === "dispatch" && replay
      ? "重播模式"
      : curEntry
        ? cleanModelName(curEntry.name, curEntry.id)
        : curId
          ? cleanModelName(null, curId)
          : activeMode === "chat"
            ? chatModel
            : d.model.kind === "tier"
              ? d.model.tier
              : d.model.id;
  const curModelSub =
    activeMode === "dispatch" && replay
      ? d.replayId.trim()
        ? `replay:${d.replayId.trim()}`
        : "replay · 不計費"
      : curEntry
        ? `${channelLabel(curEntry.provider, curProviders)} · ${curEntry.id}`
        : curId ?? "讀取模型目錄…";

  const billingNote =
    replay
      ? "不呼叫模型"
      : dpProvider === "anthropic"
        ? d.auth === "api"
          ? "API 計費"
          : "本機訂閱"
        : dpResolved.entry?.via_pass && dpModels?.pass?.usable?.dispatch
          ? "Pass 額度"
          : null;

  const cwdTrimmed = d.cwd.trim();
  const cwdDisplay = cwdTrimmed || "未指定目錄（點此選擇資料夾）";
  const cwdShort = shortCwd(cwdTrimmed);
  const errBanner = activeMode === "chat" ? chatErr : dpErr;

  return (
    <div
      ref={cardRef}
      className={`sc-card${activeMode === "chat" && attach.drop.over ? " is-over" : ""}`}
      data-mode={activeMode}
      {...(activeMode === "chat" ? attach.drop.handlers : {})}
    >
      {/* 頂欄：雙模式切換（固定模式時不佔位） */}
      {!fixedMode ? (
        <div className="sc-top">
          <div className="sc-modes" role="tablist" aria-label="選擇互動動作">
            <button
              type="button"
              role="tab"
              className="sc-mode-tab"
              aria-selected={activeMode === "chat"}
              onClick={() => setMode("chat")}
            >
              聊天
            </button>
            <button
              type="button"
              role="tab"
              className="sc-mode-tab"
              aria-selected={activeMode === "dispatch"}
              onClick={() => setMode("dispatch")}
            >
              派工
            </button>
          </div>
          <span className="sc-mode-desc">
            {activeMode === "chat"
              ? "純多輪對話與讀檔討論 · 不觸碰專案目錄"
              : "交由外部官方 CLI 進指定資料夾讀寫檔案與執行測試"}
          </span>
        </div>
      ) : null}

      {/* 派工模式專屬：工作目錄 ＋ 單行執行器／權限摘要 ＋ 孔版半圓打孔撕線 */}
      {activeMode === "dispatch" ? (
        <div className="sc-dp-ctx-wrap">
          <div className="sc-dp-ctx">
            <button
              type="button"
              className={`sc-cwd-btn${!cwdTrimmed ? " is-empty" : ""}`}
              aria-expanded={pop === "cwd"}
              onClick={() => togglePop("cwd")}
              title={cwdTrimmed || "點擊選擇或輸入工作資料夾"}
            >
              <span className="sc-cwd-k">目錄</span>
              <span className="code sc-cwd-v">{cwdShort ? `${cwdShort} (${cwdTrimmed})` : cwdDisplay}</span>
              <span className="sc-caret" aria-hidden="true">
                ▾
              </span>
            </button>

            <div className="sc-eng-line">
              <span className="sc-eng-k">執行器</span>
              <b className="sc-eng-name">{replay ? "重播" : effHarness ? harnessName(effHarness) : "自動"}</b>
              {billingNote ? <span className="sc-eng-note">{billingNote}</span> : null}
              {d.yolo ? <span className="dp-tag solid">yolo</span> : null}
              <button
                type="button"
                className={`sc-opt-btn${hBlocked ? " is-warn" : ""}`}
                aria-expanded={pop === "engine"}
                onClick={() => togglePop("engine")}
              >
                {hBlocked ? `${hBlocked} ▾` : "引擎與權限 ▾"}
              </button>
            </div>
          </div>

          {pop === "cwd" ? (
            <div className="sc-drawer" role="region" aria-label="選擇工作目錄">
              <CwdPicker value={d.cwd} onChange={(v) => setDraftPatch({ cwd: v })} />
              <div className="sc-drawer-foot">
                <button type="button" className="dp-mini" onClick={() => setPop(null)}>
                  完成
                </button>
              </div>
            </div>
          ) : null}

          {(pop === "engine" || hBlocked) ? (
            <div className="sc-drawer" role="region" aria-label="執行器與權限設定">
              <HarnessPicker
                hs={hs}
                error={hsErr}
                sel={d.harness}
                onSel={(h) => setDraftPatch({ harness: h })}
                nativeAuto={nativeAuto}
                provider={dpProvider}
                openrouterTwin={openrouterTwin}
                onSwitchModel={(m) => setDraftPatch({ model: { kind: "id", id: m.id }, harness: "auto" })}
                replayId={d.replayId}
                onReplayId={(v) => setDraftPatch({ replayId: v })}
              />
              {pop === "engine" ? (
                <>
                  <div className="sc-drawer-sep" />
                  <Permissions d={d} set={setDraftPatch} harness={effHarness} provider={dpProvider} replay={replay} />
                  <div className="sc-drawer-foot">
                    <button type="button" className="dp-mini" onClick={() => setPop(null)}>
                      收起
                    </button>
                  </div>
                </>
              ) : null}
            </div>
          ) : null}

          {pop === "title" ? (
            <div className="sc-drawer sc-drawer-compact">
              <label className="sc-inline-lbl" htmlFor="sc-dp-title">
                工單標題（選填）
              </label>
              <input
                id="sc-dp-title"
                className="dp-in"
                value={d.title}
                onChange={(e) => setDraftPatch({ title: e.target.value })}
                placeholder="留空＝取任務內容前 40 字"
              />
            </div>
          ) : null}

          {endpointOff ? (
            <div className="warn sc-inline-warn" role="alert">
              Claude Code 要走 <span className="code">{endpointOff}</span> 端點，但尚未設定該廠金鑰，送出會失敗。
            </div>
          ) : null}

          <div className="sc-perf" aria-hidden="true" />
        </div>
      ) : null}

      {/* 聊天模式：選填系統提示詞抽屜 */}
      {activeMode === "chat" && pop === "system" ? (
        <div className="sc-drawer sc-drawer-compact" role="region" aria-label="系統提示詞">
          <label className="sc-inline-lbl" htmlFor="sc-chat-sys">
            系統提示詞（選填，套用於這段新對話）
          </label>
          <textarea
            id="sc-chat-sys"
            className="dp-in sc-sys-in"
            rows={3}
            value={chatSystem}
            onChange={(e) => setChatSystem(e.target.value)}
            placeholder="例如：請用繁體中文回答，先講結論再列步驟…"
          />
        </div>
      ) : null}

      {errBanner ? (
        <div className="warn sc-inline-warn" role="alert">
          <b>{activeMode === "chat" ? "未能送出訊息" : "未能送出派工"}</b>：{errBanner}
        </div>
      ) : null}

      {/* 核心輸入區 */}
      <form className="sc-form" onSubmit={onFormSubmit}>
        {activeMode === "chat" ? (
          <div className="sc-att-area">
            <AttachTray a={attach} />
            <AttachNotes a={attach} />
            {attach.drop.input("")}
          </div>
        ) : null}

        <div className="sc-input-wrap">
          <textarea
            ref={taRef}
            className="sc-textarea"
            value={activeText}
            onChange={(e) => {
              if (activeMode === "chat") setChatText(e.target.value);
              else setDraftPatch({ prompt: e.target.value });
            }}
            onKeyDown={onTaKey}
            onPaste={activeMode === "chat" ? attach.onPaste : undefined}
            placeholder={
              activeMode === "chat"
                ? `寫下想討論的問題，或直接貼上／拖入圖片、PDF、文件與錄音共讀…（按 ${sendKeyName(sendKey)} 送出）`
                : `寫下要交代 Agent 進資料夾做的事：目標、影響範圍與驗證方式…（按 ${sendKeyName(sendKey)} 送出）`
            }
            aria-label={activeMode === "chat" ? "聊天訊息內容" : "派工任務內容"}
            autoFocus
            spellCheck={false}
          />
        </div>

        {/* 浮層選單：挑模型／思考強度／附件／送出鍵 */}
        {pop === "model" ? (
          <div className="sc-pop sc-pop-model" role="dialog" aria-label="選擇模型">
            {activeMode === "chat" ? (
              <ModelPicker
                data={cm.data}
                list={cm.list}
                idx={cm.idx}
                error={cm.error}
                sel={toSel(chatModel)}
                onSel={(s) => {
                  setChatModel(s.kind === "tier" ? s.tier : s.id);
                  setPop(null);
                }}
                longtail={chatLongtail}
                onLongtail={setChatLongtail}
                replay={false}
                resolved={{ id: chatRes.id, entry: chatRes.entry }}
                harnessMarks={false}
                compact
              />
            ) : (
              <ModelPicker
                data={dpModels}
                list={dpList}
                idx={dpIdx}
                error={dpModelsErr}
                sel={d.model}
                onSel={(m) => {
                  setDraftPatch({ model: m });
                  setPop(null);
                }}
                longtail={d.longtail}
                onLongtail={(v) => setDraftPatch({ longtail: v })}
                replay={replay}
                resolved={dpResolved}
                harnessMarks
                compact
              />
            )}
          </div>
        ) : null}

        {pop === "effort" ? (
          <div className="sc-pop sc-pop-sm" role="dialog" aria-label="推理思考強度">
            <div className="dp-fh">
              <span className="lbl">Effort</span>
              <span className="zh">推理思考強度</span>
            </div>
            <div className="sim" role="group" aria-label="思考強度選項">
              <button
                type="button"
                aria-pressed={(activeMode === "chat" ? activeChatEffort : activeDpEffort) === ""}
                onClick={() => {
                  if (activeMode === "chat") setChatEffort("");
                  else setDraftPatch({ effort: "" });
                  setPop(null);
                }}
              >
                預設
              </button>
              {(activeMode === "chat" ? chatEfforts : dpEffortOptions).map((ef) => (
                <button
                  key={ef}
                  type="button"
                  aria-pressed={(activeMode === "chat" ? activeChatEffort : activeDpEffort) === ef}
                  title={EFFORT_INFO[ef]?.note}
                  onClick={() => {
                    if (activeMode === "chat") setChatEffort(ef);
                    else setDraftPatch({ effort: ef });
                    setPop(null);
                  }}
                >
                  {EFFORT_INFO[ef]?.short ?? ef}
                </button>
              ))}
            </div>
          </div>
        ) : null}

        {activeMode === "chat" && pop === "attach" ? (
          <div className="sc-pop sc-pop-sm" role="dialog" aria-label="附加檔案">
            <AttachPicker a={attach} />
          </div>
        ) : null}

        {pop === "key" ? (
          <div className="sc-pop sc-pop-sm" role="dialog" aria-label="送出快捷鍵">
            <SendKeyOptions onPicked={() => setPop(null)} />
          </div>
        ) : null}

        {/* 底欄：雙層模型名片、旁路通道切換、思考強度、附件／選填項、送出鍵與主鈕 */}
        <div className="sc-foot">
          <div className="sc-model-group">
            <button
              type="button"
              className="sc-model-btn"
              aria-expanded={pop === "model"}
              onClick={() => togglePop("model")}
              title="切換模型"
            >
              <span className="sc-mc-top">
                <span className="sc-mc-name">{curModelName}</span>
                <span className="sc-caret" aria-hidden="true">
                  ▾
                </span>
              </span>
              <span className="sc-mc-sub code">{curModelSub}</span>
            </button>

            {activeMode === "chat" && chatRes.entry && chatChannels.length >= 2 ? (
              <ChannelSwitch
                channels={chatChannels}
                current={chatRes.entry}
                providerLabels={cm.data?.providers}
                priceOf={(x) => fmtPricing(x.pricing)}
                onPick={(pickedEntry) => {
                  void recordRecentModel(pickedEntry);
                  setChatModel(pickedEntry.id);
                }}
                compact
              />
            ) : null}

            {activeMode === "dispatch" && dpResolved.entry && dpChannels.length >= 2 ? (
              <ChannelSwitch
                channels={dpChannels}
                current={dpResolved.entry}
                providerLabels={dpModels?.providers}
                priceOf={(x) => fmtPricing(x.pricing)}
                onPick={(pickedEntry) => {
                  void recordRecentModel(pickedEntry);
                  setDraftPatch({ model: { kind: "id", id: pickedEntry.id } });
                }}
                compact
              />
            ) : null}
          </div>

          {(activeMode === "chat" ? chatEfforts : dpEffortOptions).length > 0 ? (
            <button
              type="button"
              className="sc-pill"
              aria-expanded={pop === "effort"}
              onClick={() => togglePop("effort")}
              title="調整推理思考強度"
            >
              思考 <b>{(activeMode === "chat" ? activeChatEffort : activeDpEffort) || "預設"}</b> ▾
            </button>
          ) : null}

          {activeMode === "chat" ? (
            <>
              <button
                type="button"
                className="sc-pill"
                aria-expanded={pop === "attach"}
                onClick={() => togglePop("attach")}
                title="附上檔案、圖片，或從作品牆挑選"
              >
                ＋ 附加檔案
                {attach.items.length > 0 ? <b className="n">{attach.items.length}</b> : null}
              </button>
              <button
                type="button"
                className={`sc-pill${chatSystem.trim() ? " is-on" : ""}`}
                aria-expanded={pop === "system"}
                onClick={() => togglePop("system")}
              >
                系統提示{chatSystem.trim() ? "：有" : ""}
              </button>
            </>
          ) : (
            <button
              type="button"
              className={`sc-pill${d.title.trim() ? " is-on" : ""}`}
              aria-expanded={pop === "title"}
              onClick={() => togglePop("title")}
            >
              標題{d.title.trim() ? `：${d.title.trim().slice(0, 8)}` : ""}
            </button>
          )}

          <div className="sc-foot-r">
            <button
              type="button"
              className="sc-key-btn"
              aria-expanded={pop === "key"}
              onClick={() => togglePop("key")}
              title="切換送出快捷鍵"
            >
              <SendKeyCap mode={sendKey} />
            </button>

            {activeMode === "chat" ? (
              <button
                type="submit"
                className="stamp-btn sc-go"
                disabled={!chatCanSend}
                title={attach.why ?? (!chatCanSend ? "請先輸入訊息或附加檔案" : sendKeyName(sendKey))}
              >
                {chatBusy ? (
                  "送出中…"
                ) : attach.uploading ? (
                  "上傳中…"
                ) : (
                  <>
                    <b className="sc-arrow">→</b>開始聊天
                  </>
                )}
              </button>
            ) : (
              <button
                type="submit"
                className="stamp-btn sc-go"
                disabled={!dpCanSend}
                title={!dpCanSend ? "請先寫下要交代的任務內容" : sendKeyName(sendKey)}
              >
                {dpBusy ? (
                  "派工中…"
                ) : (
                  <>
                    <b className="sc-arrow">→</b>開始派工
                  </>
                )}
              </button>
            )}
          </div>
        </div>
      </form>

      {activeMode === "chat" && attach.drop.over ? (
        <div className="cx-dropmsg" aria-hidden="true">
          放開即可附加檔案{attach.blind ? "（目前模型不支援看圖，圖片會略過）" : ""}
        </div>
      ) : null}
    </div>
  );
}
