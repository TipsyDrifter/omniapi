import { useEffect, useState, type ReactElement } from "react";
import { Link, Navigate, useNavigate, useParams, useSearchParams } from "react-router-dom";
import type { GenKind, GenRequest } from "@/api/types";
import { clearCarry, injectDemoFailures, isRunning, loadGenerations, loadOptions, selectKindTrayIds, setTrayCollapsed, startGeneration, useMake } from "@/store/make";
import { Glyph, ImageForm, KINDS, KIND_META, MusicForm, SpeechForm, TranscriptForm, Tray, VideoForm, isGenKind, lastKind, rememberKind, type FormProps } from "@/components/make";
import PassBanner from "@/components/PassBanner";
import { ApiError } from "@/api/client";

/* 生成 `/make/:kind`（1.1-M3，D32–D35）：不開 Claude Code 也能生圖、改圖、生語音、作曲、轉錄。
   沿用新對話的排法：主要輸入在左、模型與參數在中、出件口在右；出件口沒東西時收起，寬度還給左邊兩欄。
   `/make` 轉到上次用的那一種。 */
export default function MakePage() {
  const { kind } = useParams();
  if (!isGenKind(kind)) return <Navigate to={`/make/${lastKind()}`} replace />;
  return <Make kind={kind} />;
}

/** 每一種模態的表單（加了模態沒加表單＝編譯不過） */
const FORMS: Record<GenKind, (p: FormProps) => ReactElement> = { image: ImageForm, speech: SpeechForm, music: MusicForm, transcript: TranscriptForm, video: VideoForm };

const SUBS: Record<GenKind, string> = {
  image: "送出後留在這頁，成品從右側出件；放一張來源圖即轉為改圖",
  speech: "合成後直接從右側出件試聽與收存",
  music: "譜曲約需 1～3 分鐘；送出後可先離開，完成會自動收進作品",
  transcript: "放入錄音檔，整理好的逐字稿會從右側出件",
  video: "每支約需 1～5 分鐘；送出前會再次列出預估費用供你確認",
};

function Make({ kind }: { kind: GenKind }) {
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const opts = useMake((s) => s.options);
  const optsError = useMake((s) => s.optionsError);
  const trayIds = useMake(selectKindTrayIds(kind));
  const trayCollapsed = useMake((s) => !!s.trayCollapsed[kind]);
  const trayRunning = useMake((s) => trayIds.some((id) => isRunning(s.gens[id])));
  const carry = useMake((s) => s.carry);

  useEffect(() => {
    void loadOptions();
    void loadGenerations().catch(() => {});
  }, []);
  useEffect(() => rememberKind(kind), [kind]);

  // 開發／沙盒才有的示意開關：?demo=fail 塞幾張假的失敗卡（截圖、看排版用）
  const demo = params.get("demo");
  const demoOk = import.meta.env.DEV || opts?.sandbox === true;
  useEffect(() => {
    if (demo === "fail" && demoOk) injectDemoFailures(kind === "video" ? "video" : "other");
  }, [demo, demoOk, kind]);

  const [busy, setBusy] = useState<GenKind | null>(null);
  const [errors, setErrors] = useState<Partial<Record<GenKind, string>>>({});
  async function send(req: GenRequest) {
    if (busy) return;
    setBusy(req.kind);
    setErrors((o) => ({ ...o, [req.kind]: undefined }));
    try {
      await startGeneration(req);
      clearCarry(); // 送出了：「從作品牆帶入」那一行任務完成
    } catch (e) {
      const msg = e instanceof ApiError || e instanceof Error ? e.message : String(e);
      setErrors((o) => ({ ...o, [req.kind]: msg }));
    } finally {
      setBusy(null);
    }
  }

  const formProps = { opts, optsError, busy: busy === kind, error: errors[kind] ?? null, onSend: (r: GenRequest) => void send(r) };
  const Form = FORMS[kind];
  const open = trayIds.length > 0 && !trayCollapsed;

  return (
    <section className="wrap mk">
      <div className="sechead mk-head">
        <h2>
          <span className="ovp" data-t="Make">
            Make
          </span>
        </h2>
        <span className="zh">生成</span>
        <span className="dp-sub">{SUBS[kind]}</span>
        <div className="mk-head-r">
          {trayIds.length > 0 && trayCollapsed ? (
            <button
              type="button"
              className="mk-mini strong mk-tray-peek"
              onClick={() => setTrayCollapsed(kind, false)}
              title="展開本次同模態出件口"
            >
              {trayRunning ? <span className="drum" aria-hidden="true" /> : null}
              <span>
                展開本次出件（<span className="n">{trayIds.length}</span>）
              </span>
            </button>
          ) : null}
          <div className="mk-tabs" role="tablist" aria-label="模態">
            {KINDS.map((k) => (
              <button key={k} type="button" role="tab" aria-selected={k === kind} onClick={() => navigate(`/make/${k}`)}>
                <Glyph kind={k} />
                <b>{KIND_META[k].zh}</b>
                <small>{KIND_META[k].en}</small>
              </button>
            ))}
          </div>
        </div>
      </div>
      <PassBanner />
      {opts?.sandbox ? (
        <div className="warn mk-sandbox">
          <b>離線沙盒</b>：不呼叫供應商、不花錢，做出來的是示範檔（圖是色塊、聲音是嗶聲、影片是一支 2 秒的示範片）。
        </div>
      ) : opts?.offline ? (
        <div className="warn mk-sandbox">
          <b>離線模式</b>：目前不連線呼叫供應商，送出不會執行。
        </div>
      ) : null}
      {carry && carry.kind === kind ? (
        <div className="mk-carry" role="status">
          {carry.thumb ? <img className="mk-carry-th" src={carry.thumb} alt="" /> : <Glyph kind={carry.artKind} size="lg" />}
          <span className="mk-carry-t">
            <span>
              <b>從作品牆帶入：</b>
              {carry.what}
              {/* 影片相關的新畫面不顯示內部編號；圖片、音檔的這一行照舊 */}
              {carry.kind === "video" ? null : <span className="code">{carry.id}</span>}
              <span className="mk-carry-why">尚未送出——確認預估費用後即可開始。</span>
            </span>
            {carry.note ? <span className="mk-carry-note">{carry.note}</span> : null}
          </span>
          <span className="mk-carry-acts">
            <Link className="mk-mini" to={`/works/${carry.id}`}>
              回到這件作品
            </Link>
            <button type="button" className="mk-mini" onClick={clearCarry}>
              取消帶入
            </button>
          </span>
        </div>
      ) : null}

      <div className={`mk-grid${open ? " with-tray" : ""}`} data-kind={kind}>
        {/* .mk-form：寬版 display:contents（兩欄照舊是 grid 的直接子項）；窄的時候併成一欄、送出列排最後（rwd.css） */}
        <div className="mk-form">
          <Form {...formProps} />
        </div>
        {open ? <Tray kind={kind} ids={trayIds} onCollapse={() => setTrayCollapsed(kind, true)} /> : null}
      </div>
    </section>
  );
}
