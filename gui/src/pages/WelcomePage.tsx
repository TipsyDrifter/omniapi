import { useEffect, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { Link, useNavigate } from "react-router-dom";
import type { PassView, SettingsPatch, Slot, TierMap } from "@/api/types";
import { SLOTS } from "@/api/types";
import { GetKeyHint, KeyInput, KeyMetaLine, TestBox, type KeyInputHandle, type KeyMeta, type TestState } from "@/components/settings/KeyParts";
import McpHub from "@/components/settings/McpHub";
import { PASS_MOD_CAPS } from "@/components/settings/PassPanel";
import ToolsList, { claudeLoggedIn } from "@/components/settings/ToolsList";
import { allModels, knownModalities, isRetired, MOD, MOD_ORDER, providerOfSlot, slotOf, TIER_NAMES, type Modality } from "@/lib/catalog";
import { useTier } from "@/lib/rwd";
import { activatePass, loadMcpClients, loadModels, loadSettings, loadTools, saveSettings, testKey, useSettings } from "@/store/settings";

/* 首次啟動引導 /welcome：獨立一整頁，支援「試玩邀請碼快車道」與「自備 API key（13 家一次多填並批次測試儲存）」雙軌開通。 */

export const WELCOME_KEY = "omniapi.welcome";
/** 略過或走完：記在這個瀏覽器，之後不再自動帶過來 */
export function markWelcome(v: "skipped" | "done"): void {
  try {
    localStorage.setItem(WELCOME_KEY, v);
  } catch {
    /* 無痕模式：這次照樣離開 */
  }
}

/** 每家一句話（事實，不是推薦排名）；徽章同 */
const PITCH: Record<Slot, string> = {
  openai: "文字、生圖、語音、轉錄都有。一把 key 能用到的功能最多。",
  anthropic: "Claude 系列文字模型（走 API 計費）。若只想用訂閱派工給 Claude Code，不必填這把。",
  gemini: "文字、生圖、語音、Lyria 音樂與短片（短片與音樂需開 Gemini 付費層）。",
  deepseek: "輕快省錢的文字與推理模型，內建的 cheap 等級預設指到這一家。",
  xai: "Grok 系列文字與深度推理模型，支援直連聊天與 Grok Build CLI 派工。",
  minimax: "MiniMax M4 系列推理與長文模型，支援直連聊天與 Claude Code 派工。",
  moonshot: "Kimi K3 系列長上下文與推理模型，支援直連聊天與 Kimi Code／Claude Code 派工。",
  zai: "GLM-6 系列程式與推理模型，支援直連聊天與 Claude Code 派工。",
  qwen: "阿里雲百煉 Qwen3.6 系列多語言與程式模型，支援直連聊天與 Qwen Code／Claude Code 派工。",
  mistral: "Mistral Large、Magistral 與 Codestral 系列，支援直連聊天與 Mistral Vibe CLI 派工。",
  openrouter: "一把 key 接通多家文字模型、FLUX 等圖片模型與各家短片模型。",
  elevenlabs: "高表現力語音合成與音樂編曲（無文字模型）。",
  kie: "Suno 音樂生成與分軌、歌詞（無文字模型）。",
};
const BADGE: Partial<Record<Slot, string>> = { openai: "功能最多", deepseek: "內建 cheap" };

function Wg({ m }: { m: Modality }) {
  return (
    <i className={`mk-wg ${MOD[m].k} sm`} title={MOD[m].zh}>
      {MOD[m].g}
    </i>
  );
}

export default function WelcomePage() {
  const navigate = useNavigate();
  const settings = useSettings((s) => s.settings);
  const models = useSettings((s) => s.models);
  const tools = useSettings((s) => s.tools);
  const passBusy = useSettings((s) => s.passBusy);
  const narrow = useTier() === "s";

  const [entryMode, setEntryMode] = useState<"pass" | "byok">("pass");
  // 邀請碼軌道狀態
  const [passCode, setPassCode] = useState("");
  const [passAdv, setPassAdv] = useState(false);
  const [passUrl, setPassUrl] = useState("");
  const [passErr, setPassErr] = useState<string | null>(null);
  const [passDone, setPassDone] = useState<PassView | null>(null);

  // BYOK 批次多填軌道狀態（每家獨立展開、各自輸入框 ref、獨立測試狀態）
  const [openSlots, setOpenSlots] = useState<Partial<Record<Slot, boolean>>>({ openai: true, gemini: true, deepseek: true });
  const [metas, setMetas] = useState<Partial<Record<Slot, KeyMeta | null>>>({});
  const [tests, setTests] = useState<Partial<Record<Slot, TestState>>>({});
  const [batchBusy, setBatchBusy] = useState(false);
  const [saveBusy, setSaveBusy] = useState(false);
  const [saveErr, setSaveErr] = useState<string | null>(null);
  const [savedSlots, setSavedSlots] = useState<Slot[] | null>(null);
  const [fixed, setFixed] = useState<{ label: string; tiers: TierMap } | null>(null);
  const [fixBusy, setFixBusy] = useState(false);
  const inputsRef = useRef<Partial<Record<Slot, KeyInputHandle | null>>>({});

  useEffect(() => {
    document.title = "第一次使用 · OmniAPI 制作所";
    void loadModels();
    void loadTools();
    void loadMcpClients();
    const refs = inputsRef;
    return () => {
      for (const s of SLOTS) refs.current[s]?.clear();
      document.title = "OmniAPI 制作所";
    };
  }, []);

  useEffect(() => {
    window.scrollTo({ top: 0 });
  }, [passDone, savedSlots]);

  const list = useMemo(() => allModels(models), [models]);
  const modsOf = (s: Slot): Modality[] => knownModalities(models?.providers?.[providerOfSlot(s, settings)]?.modalities as string[] | undefined);
  const countOf = (s: Slot, mod?: Modality) => list.filter((m) => slotOf(m.provider, models) === s && !isRetired(m) && m.status !== "discovered" && (!mod || m.modality === mod)).length;

  const filledSlots = useMemo(() => SLOTS.filter((s) => !!metas[s]), [metas]);
  const passedCount = useMemo(
    () => filledSlots.filter((s) => tests[s]?.st === "done" && (tests[s] as { st: "done"; res: { ok: boolean | null } }).res.ok === true).length,
    [filledSlots, tests],
  );
  const failedCount = useMemo(
    () => filledSlots.filter((s) => tests[s]?.st === "done" && (tests[s] as { st: "done"; res: { ok: boolean | null } }).res.ok === false).length,
    [filledSlots, tests],
  );

  const skip = () => {
    markWelcome("skipped");
    for (const s of SLOTS) inputsRef.current[s]?.clear();
    navigate("/");
  };

  const toggleSlot = (s: Slot) => {
    setOpenSlots((prev) => ({ ...prev, [s]: !prev[s] }));
  };

  const onSlotMeta = (s: Slot, m: KeyMeta | null) => {
    setMetas((prev) => ({ ...prev, [s]: m }));
    // 改貼內容後清掉該家舊的測試結果，避免誤判
    setTests((prev) => (prev[s]?.st === "done" ? { ...prev, [s]: { st: "untested" } } : prev));
    setSaveErr(null);
  };

  const testOne = async (s: Slot) => {
    const val = inputsRef.current[s]?.value() ?? "";
    if (!val) return;
    setOpenSlots((prev) => ({ ...prev, [s]: true }));
    setTests((prev) => ({ ...prev, [s]: { st: "testing" } }));
    try {
      const res = await testKey(s, val);
      setTests((prev) => ({ ...prev, [s]: { st: "done", res } }));
    } catch {
      setTests((prev) => ({
        ...prev,
        [s]: {
          st: "done",
          res: { provider: s, key: { set: true, last4: val.slice(-4) }, ok: false, reason: "network", message: "", checked_at: Date.now() / 1000 },
        },
      }));
    }
  };

  const testAll = async () => {
    const targets = SLOTS.filter((s) => !!(inputsRef.current[s]?.value() ?? ""));
    if (!targets.length || batchBusy) return;
    setBatchBusy(true);
    setSaveErr(null);
    await Promise.all(targets.map((s) => testOne(s)));
    setBatchBusy(false);
  };

  const saveAllByok = async () => {
    const entries: [Slot, string][] = [];
    for (const s of SLOTS) {
      const v = inputsRef.current[s]?.value() ?? "";
      if (v) entries.push([s, v]);
    }
    if (!entries.length || saveBusy) return;
    setSaveBusy(true);
    setSaveErr(null);
    const providersPatch: NonNullable<SettingsPatch["providers"]> = {};
    for (const [s, key] of entries) {
      providersPatch[s] = { api_key: key, enabled: true };
    }
    const labels = entries.map(([s]) => settings?.providers[s]?.label ?? s);
    const ok = await saveSettings(
      { providers: providersPatch },
      {
        what: [entries.length === 1 ? `${labels[0]} 加了 key` : `一次設定了 ${labels.join("、")} 共 ${entries.length} 家 key`],
        sub: ["從首次啟動引導"],
      },
    );
    setSaveBusy(false);
    if (!ok) {
      setSaveErr("未能儲存：本機服務沒有回應或拒絕寫入，請再試一次。");
      return;
    }
    for (const [s] of entries) inputsRef.current[s]?.clear();
    setMetas({});
    setTests({});
    markWelcome("done");
    await loadSettings();
    setSavedSlots(entries.map(([s]) => s));
  };

  const againByok = () => {
    setSavedSlots(null);
    setPassDone(null);
    setFixed(null);
    setEntryMode("byok");
  };

  const submitPass = async () => {
    const trimmed = passCode.trim();
    if (!trimmed || passBusy) return;
    setPassErr(null);
    const res = await activatePass(trimmed, passUrl.trim() || undefined);
    if (!res.ok || !res.pass) {
      setPassErr(res.error || "邀請碼驗證未通過，請確認是否複製完整。");
      return;
    }
    setPassCode("");
    setPassDone(res.pass);
    markWelcome("done");
    await loadSettings();
  };

  const onPassKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "Enter" && !e.nativeEvent.isComposing) {
      e.preventDefault();
      void submitPass();
    }
  };

  let main: ReactNode = null;
  if (passDone) {
    const st = passDone.state;
    const mods = st?.modalities ?? ["text", "image"];
    const rem = st?.remaining_usd;
    main = (
      <>
        <div className="wl-done">
          <span className="stampbig">PASS</span>
          <div className="t">
            <b>{st?.label || "試玩邀請碼"} 已開通</b>
            <span>
              體驗額度{" "}
              <b className="n">{rem !== null && rem !== undefined ? `$${rem.toFixed(4)}` : "已就緒"}</b>
              ，不用再填任何 API key。
            </span>
          </div>
        </div>
        <div className="pass-receipt" style={{ marginTop: 18 }}>
          <div className="pass-receipt-mods">
            <span className="lbl">已解鎖能力</span>
            {PASS_MOD_CAPS.map((item) => {
              const on = mods.includes(item.key);
              return (
                <span key={item.key} className={`pass-wg${on ? "" : " off"}`}>
                  {item.label}
                  {!on && (item.key === "video" || item.key === "dispatch") ? "（依方案解鎖）" : ""}
                </span>
              );
            })}
          </div>
          <p className="x-dim" style={{ fontSize: "var(--fs-s)", margin: "10px 0 0" }}>
            已開通的能力會優先走體驗通道；額度用完時過去的對話與作品都會保留，隨時能在「設定」補上自己的 API key 無縫續用。
          </p>
        </div>
        <div style={{ marginTop: 18 }}>
          <McpHub compact />
        </div>
        <div className="wl-nav">
          <button
            type="button"
            className="lnk"
            onClick={() => {
              setPassDone(null);
              setEntryMode("byok");
            }}
          >
            也想補貼自己的 API key
          </button>
          <button type="button" className="lnk" onClick={() => navigate("/make/image")}>
            去生成一張圖
          </button>
          <span className="sp" />
          <button type="button" className="stamp-btn" onClick={() => navigate("/chat")}>
            → 直接開始聊天
          </button>
        </div>
      </>
    );
  } else if (savedSlots && savedSlots.length > 0) {
    main = (
      <DoneMulti
        slots={savedSlots}
        fixed={fixed}
        setFixed={setFixed}
        fixBusy={fixBusy}
        setFixBusy={setFixBusy}
        countOf={countOf}
        again={againByok}
      />
    );
  } else {
    main = (
      <>
        <div className="wl-doors" aria-label="OmniAPI 的三個主要入口">
          <div className="wl-door">
            <span className="lbl">01 · MAKE</span>
            <b>生成 · 去櫃台領成品</b>
            <p>給一段描述或素材，換回圖片、配音、歌曲、逐字稿與短片。成品統一收進「作品」，不碰專案資料夾。</p>
          </div>
          <div className="wl-door">
            <span className="lbl">02 · CHAT</span>
            <b>聊天 · 坐下來純討論</b>
            <p>跟各家文字模型多輪對話、拖進檔案一起看、中途隨時換模型。只讀你附上的檔案，不動電腦裡的其他東西。</p>
          </div>
          <div className="wl-door">
            <span className="lbl">03 · DISPATCH</span>
            <b>派工 · 交鑰匙進資料夾施工</b>
            <p>在首頁或「派工」工作台指定工作目錄，交給各廠官方 Agent CLI（Claude Code、Codex、Gemini、Qwen、Kimi、Vibe、Grok）讀檔施工，並即時監看與追問。</p>
          </div>
        </div>

        <h2 className="wl-q">選擇你的開工方式</h2>
        <p className="wl-qs">手上有試玩邀請碼可直接免金鑰體驗聊天與生圖；已經有各家 API key 的話，可以一次把多把金鑰都貼好並一起免費測試。</p>

        <div className="wl-gate-tabs" role="tablist" aria-label="開通方式">
          <button
            type="button"
            role="tab"
            className="wl-gate-tab"
            aria-selected={entryMode === "pass"}
            aria-pressed={entryMode === "pass"}
            onClick={() => setEntryMode("pass")}
          >
            <span className="gt-top">
              <b>我有試玩邀請碼</b>
              <span className="pass-st solid">免 API Key</span>
            </span>
            <small>輸入邀請碼立即體驗文字聊天與生圖，不用申請各家帳號。</small>
          </button>
          <button
            type="button"
            role="tab"
            className="wl-gate-tab"
            aria-selected={entryMode === "byok"}
            aria-pressed={entryMode === "byok"}
            onClick={() => setEntryMode("byok")}
          >
            <span className="gt-top">
              <b>我有自己的 API key</b>
              <span className="lbl">{SLOTS.length} 家一次多填</span>
            </span>
            <small>可同時填入多家供應商金鑰，按一下就全部免費測試並一次儲存。</small>
          </button>
        </div>

        {entryMode === "pass" ? (
          <>
            <div className="pass-form">
              <span className="lbl">OMNIAPI PASS · 體驗通行證</span>
              <p className="pass-sub" style={{ marginTop: 6 }}>
                貼上朋友分享給你的試玩邀請碼。額度只透過安全體驗通道轉發，用完隨時能補上自己的 API key，對話與作品都會保留。
              </p>
              <div className="pass-inp-row">
                <input
                  className="pass-code-inp"
                  type="text"
                  value={passCode}
                  onChange={(e) => setPassCode(e.target.value)}
                  onKeyDown={onPassKeyDown}
                  placeholder="OMNI-XXXX-XXXX"
                  aria-label="試玩邀請碼"
                  autoComplete="off"
                  spellCheck={false}
                />
                <button type="button" className="stamp-btn" disabled={!passCode.trim() || passBusy} onClick={() => void submitPass()}>
                  {passBusy ? "驗證中…" : "驗證並開通 →"}
                </button>
              </div>
              {passErr ? (
                <div className="pass-err" role="alert">
                  {passErr}
                </div>
              ) : null}
              <div className="pass-adv">
                <button type="button" className="lnk" onClick={() => setPassAdv((v) => !v)}>
                  {passAdv ? "收起體驗伺服器設定" : "自訂體驗伺服器網址（選填）"}
                </button>
                {passAdv ? (
                  <div className="pass-adv-box">
                    <label htmlFor="wl-pass-url">
                      預設連往官方體驗通道；若使用自架 Cloudflare Worker，可在這裡填入端點網址：
                    </label>
                    <input
                      id="wl-pass-url"
                      className="pass-url-inp"
                      type="url"
                      value={passUrl}
                      onChange={(e) => setPassUrl(e.target.value)}
                      placeholder={settings?.pass?.default_base_url || "https://omniapi-pass.tipsydrifter.workers.dev/v1"}
                      spellCheck={false}
                    />
                  </div>
                ) : null}
              </div>
            </div>
            <div className="wl-nav">
              <button type="button" className="lnk" onClick={skip}>
                略過，先去首頁
              </button>
              <span className="sp" />
              <button type="button" className="lnk" onClick={() => setEntryMode("byok")}>
                改貼自己的 API key →
              </button>
            </div>
          </>
        ) : (
          <>
            <div className="byok-headbar">
              <span className="x-dim">
                點開任何你有帳號的供應商貼上 key（只存在本機，畫面上只顯示末四碼）。測試只請對方列模型清單、不花錢。
              </span>
              <span className="byok-headbar-acts">
                <button
                  type="button"
                  className="lnk"
                  onClick={() => {
                    const allOpen = SLOTS.every((s) => openSlots[s]);
                    const next: Partial<Record<Slot, boolean>> = {};
                    for (const s of SLOTS) next[s] = !allOpen;
                    setOpenSlots(next);
                  }}
                >
                  {SLOTS.every((s) => openSlots[s]) ? "全部收合" : "展開全部 13 家"}
                </button>
              </span>
            </div>

            <div className="byok-list">
              {SLOTS.map((s) => {
                const p = settings?.providers[s];
                const label = p?.label ?? s;
                const open = !!openSlots[s];
                const meta = metas[s] ?? null;
                const st = tests[s] ?? { st: "untested" };
                const res = st.st === "done" ? st.res : null;
                const alreadySet = !!p?.key.set;

                let statusBadge: ReactNode = null;
                if (st.st === "testing") {
                  statusBadge = <span className="pass-st muted">測試中…</span>;
                } else if (res?.ok === true) {
                  statusBadge = <span className="pass-st solid">通過</span>;
                } else if (res?.ok === false) {
                  statusBadge = <span className="pass-st warn">未通過</span>;
                } else if (meta) {
                  statusBadge = (
                    <span className="pass-st muted">
                      待測試 · <span className="n">{meta.last4}</span>
                    </span>
                  );
                } else if (alreadySet) {
                  statusBadge = (
                    <span className="pass-st muted">
                      已設 · <span className="n">{p?.key.last4 ?? "已存"}</span>
                    </span>
                  );
                }

                return (
                  <div
                    key={s}
                    className={`byok-row${open ? " is-open" : ""}${meta ? " has-draft" : ""}${res?.ok === false ? " is-fail" : ""}`}
                    data-slot={s}
                  >
                    <button
                      type="button"
                      className="byok-sum"
                      aria-expanded={open}
                      onClick={() => toggleSlot(s)}
                    >
                      <span className="byok-name">
                        <b>{label}</b>
                        {BADGE[s] ? <span className="sample">{BADGE[s]}</span> : null}
                      </span>
                      <span className="byok-mods">
                        {modsOf(s).map((m) => (
                          <Wg key={m} m={m} />
                        ))}
                      </span>
                      <span className="byok-pitch">{PITCH[s]}</span>
                      <span className="byok-right">
                        {statusBadge}
                        <span className="byok-chev">{open ? "收起" : meta ? "編輯" : "貼 key"}</span>
                      </span>
                    </button>

                    <div className="byok-body" hidden={!open}>
                      <div className="byok-hint">
                        <GetKeyHint gk={p?.get_key} />
                        {!p?.get_key?.url && !p?.get_key?.docs ? <span>登入 {label} 後台建立一把 API key 貼到下方。</span> : null}
                      </div>
                      <div className="byok-inp-line">
                        <div className="byok-inp-wrap">
                          <KeyInput
                            ref={(el) => {
                              inputsRef.current[s] = el;
                            }}
                            label={`${label} API key`}
                            disabled={st.st === "testing" || saveBusy}
                            onMeta={(m) => onSlotMeta(s, m)}
                          />
                        </div>
                        <button
                          type="button"
                          className="btn"
                          disabled={!meta || st.st === "testing" || batchBusy || saveBusy}
                          onClick={() => void testOne(s)}
                        >
                          {st.st === "testing" ? "測試中…" : "測試這家"}
                        </button>
                        {meta ? (
                          <button
                            type="button"
                            className="lnk"
                            disabled={st.st === "testing" || saveBusy}
                            onClick={() => {
                              inputsRef.current[s]?.clear();
                              setTests((prev) => ({ ...prev, [s]: { st: "untested" } }));
                            }}
                          >
                            清除
                          </button>
                        ) : null}
                      </div>
                      <KeyMetaLine meta={meta} />
                      {st.st !== "untested" ? (
                        <div style={{ marginTop: 8 }}>
                          <TestBox t={st} label={label} />
                        </div>
                      ) : null}
                    </div>
                  </div>
                );
              })}
            </div>

            {saveErr ? (
              <div className="warn" role="alert" style={{ marginTop: 14 }}>
                <b>未能儲存</b>：{saveErr}
              </div>
            ) : null}

            <div className="wl-nav">
              <button type="button" className="lnk" onClick={skip}>
                略過，先去首頁
              </button>
              {filledSlots.length > 0 ? (
                <span className="x-dim" style={{ fontSize: "var(--fs-xs)" }}>
                  已填 <b className="n">{filledSlots.length}</b> 家
                  {passedCount > 0 ? `（${passedCount} 家通過${failedCount > 0 ? `・${failedCount} 家未通過` : ""}）` : failedCount > 0 ? `（${failedCount} 家未通過）` : ""}
                </span>
              ) : null}
              <span className="sp" />
              <button
                type="button"
                className="btn"
                disabled={filledSlots.length === 0 || batchBusy || saveBusy}
                onClick={() => void testAll()}
              >
                {batchBusy ? "批次測試中…" : `一次測試全部${filledSlots.length > 0 ? `（${filledSlots.length} 家）` : ""}`}
              </button>
              <button
                type="button"
                className="stamp-btn"
                aria-disabled={filledSlots.length === 0 || batchBusy || saveBusy}
                disabled={filledSlots.length === 0 || batchBusy || saveBusy}
                onClick={() => void saveAllByok()}
              >
                {saveBusy ? "儲存中…" : `全部存起來${filledSlots.length > 0 ? `（${filledSlots.length} 家）` : ""} →`}
              </button>
            </div>
          </>
        )}
      </>
    );
  }

  const showNoKey = claudeLoggedIn(tools);
  return (
    <div className="welcome-page">
      <header className="wl-top wrap">
        <span className="logo">
          <span className="ovp" data-t="OmniAPI">
            OmniAPI
          </span>
          <small>制作所</small>
        </span>
        <button type="button" className="skip" onClick={skip}>
          {savedSlots || passDone ? "進入首頁 →" : "略過，先去首頁 →"}
        </button>
      </header>
      <main className="wl wrap">
        <div className="wl-hero">
          <h1 className="ovp" data-t="Hello">
            Hello
          </h1>
          <span className="zh">
            第一次使用<small>輸入試玩邀請碼或一次接上多組 API key 就能開始。</small>
          </span>
        </div>
        <div className="wl-grid">
          <div className="wl-main">{main}</div>
          <aside className="wl-side">
            {showNoKey ? (
              <div className="nokey-card">
                <b>不填 key 也能做的事</b>
                <p>這台電腦的 Claude Code 已登入：可以直接派工給 Claude Code，用你的訂閱，不用 API key。按右上「略過」就能開始。</p>
              </div>
            ) : null}
            {tools ? (
              <details className="card" open={!narrow}>
                <summary>
                  <h4>
                    這台電腦上
                    <small>
                      找到 {tools.summary.found}・少 {tools.summary.missing}
                    </small>
                  </h4>
                </summary>
                <p>少了的不擋路，只是某些功能用不了。之後在「設定 › 服務資訊」看得到，裝好按「重新偵測」。</p>
                <ToolsList data={tools} compact />
              </details>
            ) : null}
          </aside>
        </div>
      </main>
    </div>
  );
}

/** 批次儲存多組 BYOK 完成頁：合併呈現各模態解鎖數、等級別名檢查與本機 MCP 接線 */
function DoneMulti(props: {
  slots: Slot[];
  fixed: { label: string; tiers: TierMap } | null;
  setFixed: (v: { label: string; tiers: TierMap }) => void;
  fixBusy: boolean;
  setFixBusy: (b: boolean) => void;
  countOf: (s: Slot, mod?: Modality) => number;
  again: () => void;
}) {
  const { slots, fixed, setFixed, fixBusy, setFixBusy, countOf, again } = props;
  const navigate = useNavigate();
  const settings = useSettings((s) => s.settings);
  const models = useSettings((s) => s.models);
  const list = useMemo(() => allModels(models), [models]);

  const labels = slots.map((s) => settings?.providers[s]?.label ?? s);
  const titleText = labels.length === 1 ? `${labels[0]} 可以用了` : `${labels.join("、")}（共 ${labels.length} 家）都可以用了`;
  const counts = MOD_ORDER.map((k) => [k, slots.reduce((sum, s) => sum + countOf(s, k), 0)] as [Modality, number]);
  const hasOpenRouter = slots.includes("openrouter");
  const hasText = counts[0][1] > 0 || hasOpenRouter;

  // 從這批剛接上的供應商中挑出第一家提供建議等級別名的文字供應商
  const sugSlot = slots.find((s) => !!settings?.providers[s]?.suggested_tiers) ?? null;
  const sug = sugSlot ? settings?.providers[sugSlot]?.suggested_tiers ?? null : null;
  const sugLabel = sugSlot ? settings?.providers[sugSlot]?.label ?? sugSlot : "";

  const tierRows = TIER_NAMES.map((t) => {
    const id = settings?.tiers[t]?.model ?? "";
    const m = list.find((x) => x.id === id || x.aliases?.includes(id));
    const s = m ? slotOf(m.provider, models) : id.includes("/") ? "openrouter" : null;
    const keyed = s ? !!settings?.providers[s]?.key.set : true;
    return { t, id, s, label: s ? settings?.providers[s]?.label ?? s : "", keyed };
  });
  const off = tierRows.filter((r) => !r.keyed);

  const applyFix = async () => {
    if (!sug || !sugSlot) return;
    setFixBusy(true);
    const body: Record<string, string | null> = {};
    for (const t of TIER_NAMES) body[t] = sug[t] === settings?.tiers[t]?.catalog ? null : sug[t];
    const ok = await saveSettings({ tiers: body }, { what: [`等級別名都改用 ${sugLabel} 的模型`], sub: ["從首次啟動引導"] });
    setFixBusy(false);
    if (ok) setFixed({ label: sugLabel, tiers: sug });
  };

  let fix: ReactNode = null;
  if (fixed) {
    fix = (
      <div className="tierfix is-fixed">
        <div>
          <b className="t">三個等級都改用 {fixed.label} 的模型了</b>
          <table>
            <tbody>
              {TIER_NAMES.map((t) => (
                <tr key={t}>
                  <td className="l">{t}</td>
                  <td>
                    <span className="code">{fixed.tiers[t]}</span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          <span className="x-dim" style={{ fontSize: "var(--fs-xs)" }}>
            要改回來或換別的：設定 › 等級別名。
          </span>
        </div>
      </div>
    );
  } else if (!hasText) {
    fix = (
      <div className="tierfix">
        <div>
          <b className="t">剛才設定的供應商沒有文字模型</b>
          <span style={{ fontSize: "var(--fs-xs)" }}>
            生成{counts.filter(([, n]) => n).map(([k]) => MOD[k].zh).join("、")}可以用了。聊天、派工還要再接一家有文字模型的（或用 Claude Code 的訂閱派工）。
          </span>
          <div className="acts">
            <button type="button" className="btn solid" onClick={again}>
              再補填一家
            </button>
          </div>
        </div>
      </div>
    );
  } else if (off.length && sug) {
    fix = (
      <div className="tierfix">
        <div>
          <b className="t">內建的等級別名有 {off.length} 個指到你還沒有 key 的供應商</b>
          <table className="tf-map">
            <tbody>
              {tierRows.map((r) => (
                <tr key={r.t}>
                  <td className="l">{r.t}</td>
                  <td className="from">
                    <span className="code">{r.id}</span>{" "}
                    <span className="x-dim">
                      {r.label}
                      {r.keyed ? "" : "（沒有 key）"}
                    </span>
                  </td>
                  <td className="arr">→</td>
                  <td className="to">
                    <span className="code">{sug[r.t as keyof TierMap]}</span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          <span className="x-dim" style={{ fontSize: "var(--fs-xs)" }}>
            不改的話，用 cheap 聊天、派工（內建預設）會失敗。右邊是 {sugLabel} 的便宜／一般／最強，之後隨時能在設定裡換。
          </span>
          <div className="acts">
            <button type="button" className="btn solid" onClick={() => void applyFix()} disabled={fixBusy}>
              {fixBusy ? "改中…" : `三個都改用 ${sugLabel} 的`}
            </button>
            <Link className="lnk" to="/settings?sec=s-tiers">
              我自己挑
            </Link>
          </div>
        </div>
      </div>
    );
  } else if (off.length && !sug) {
    fix = (
      <div className="tierfix">
        <div>
          <b className="t">等級別名還指著內建的模型</b>
          <span style={{ fontSize: "var(--fs-xs)" }}>
            有 {off.length} 個指到你還沒有 key 的供應商（{off.map((r) => `${r.t} → ${r.id}`).join("、")}）。OpenRouter 的模型是現查的，等清單回來（約幾秒）再到「設定 › 等級別名」挑。
          </span>
          <div className="acts">
            <Link className="btn solid" to="/settings?sec=s-tiers">
              去挑等級別名
            </Link>
          </div>
        </div>
      </div>
    );
  }

  return (
    <>
      <div className="wl-done">
        <span className="stampbig">OK</span>
        <div className="t">
          <b>{titleText}</b>
          <span>已全部存起來、立即生效，不用重啟。</span>
        </div>
      </div>
      <div className="unl" style={{ marginTop: 18 }}>
        {counts.map(([k, n]) => (
          <div key={k} className={n ? "" : "zero"}>
            <b>{hasOpenRouter && k === "text" && !n ? "—" : n}</b>
            <span>
              <Wg m={k} />
              {MOD[k].zh}
            </span>
          </div>
        ))}
      </div>
      {hasOpenRouter ? (
        <p className="x-dim" style={{ fontSize: "var(--fs-xs)", marginTop: 6 }}>
          OpenRouter 的文字、圖片與短片模型都是即時查詢的：清單抓回來後在「模型」與「生成」頁都看得到。
        </p>
      ) : null}
      {fix ? <div style={{ marginTop: 18 }}>{fix}</div> : null}
      <div style={{ marginTop: 18 }}>
        <McpHub compact />
      </div>
      <div className="wl-nav">
        <button type="button" className="lnk" onClick={again}>
          再補填其他家
        </button>
        <button type="button" className="lnk" onClick={() => navigate("/dispatch")}>
          去派工工作台
        </button>
        <span className="sp" />
        {hasText ? (
          <button type="button" className="stamp-btn" onClick={() => navigate("/chat")}>
            → 開始聊天
          </button>
        ) : (
          <button type="button" className="stamp-btn" onClick={() => navigate("/make")}>
            → 去生成
          </button>
        )}
      </div>
    </>
  );
}
