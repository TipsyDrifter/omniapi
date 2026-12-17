import { useEffect } from "react";
import { Navigate, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import TopBar from "@/components/TopBar";
import Footer from "@/components/Footer";
import TabBar from "@/components/TabBar";
import { useTapReasons } from "@/lib/rwd";
import { bootBoard } from "@/store/board";
import { bootMake } from "@/store/make";
import { bootSettings, selectNoKey, useSettings } from "@/store/settings";
import HomePage from "@/pages/HomePage";
import DispatchPage from "@/pages/DispatchPage";
import CostsPage from "@/pages/CostsPage";
import ChatPage from "@/pages/ChatPage";
import MakePage from "@/pages/MakePage";
import WorksPage from "@/pages/WorksPage";
import SettingsPage from "@/pages/SettingsPage";
import ModelsPage from "@/pages/ModelsPage";
import WelcomePage, { WELCOME_KEY } from "@/pages/WelcomePage";
import { bootWorks } from "@/store/works";

/* 路由：/ 獨立置中首頁（聊天／派工雙模起手式）、/dispatch 與 /runs/:id 派工工作台、
   /chat 與 /chat/:id 聊天、/make 與 /make/:kind 生成、/works 與 /works/:id 作品牆、
   /costs 費用、/models 模型、/settings 設定、/welcome 首次啟動引導；
   舊路徑 /new 平滑轉導至派工工作台或首頁並保留預填參數。 */
export default function App() {
  useEffect(() => {
    bootBoard();
    bootMake();
    bootWorks();
    bootSettings();
  }, []);
  useTapReasons();
  useWelcomeRedirect();
  // 深一層的頁（單筆工單、手機新派工、一段聊天、手機新聊天）：S 段收起頂欄與分頁列，換成頁面自己的返回列（.ctxbar，rwd.css）
  const { pathname, search } = useLocation();
  const qs = new URLSearchParams(search);
  const deep =
    /^\/runs\/[^/]+/.test(pathname) ||
    (pathname === "/dispatch" && (qs.has("new") || qs.has("compose"))) ||
    /^\/chat\/[^/]+/.test(pathname) ||
    (pathname === "/chat" && qs.has("new"));
  useEffect(() => {
    document.documentElement.classList.toggle("deep", deep);
  }, [deep]);
  const welcome = pathname === "/welcome";
  useEffect(() => {
    document.documentElement.classList.toggle("on-welcome", welcome);
  }, [welcome]);
  if (welcome) return <WelcomePage />;
  return (
    <>
      <TopBar />
      <main>
        <Routes>
          <Route path="/" element={<HomePage />} />
          <Route path="/dispatch" element={<DispatchPage />} />
          <Route path="/runs/:id" element={<DispatchPage />} />
          <Route path="/new" element={<LegacyNewRedirect />} />
          <Route path="/costs" element={<CostsPage />} />
          <Route path="/chat" element={<ChatPage />} />
          <Route path="/chat/:id" element={<ChatPage />} />
          <Route path="/make" element={<MakePage />} />
          <Route path="/make/:kind" element={<MakePage />} />
          {/* 牆與燈箱同一個元件：開關燈箱不重掛牆，捲動位置與已載入的頁都留著 */}
          <Route path="/works/:id?" element={<WorksPage />} />
          <Route path="/models" element={<ModelsPage />} />
          <Route path="/settings" element={<SettingsPage />} />
          <Route path="*" element={<NotFound />} />
        </Routes>
      </main>
      <Footer />
      <TabBar />
    </>
  );
}

/** 舊路徑 `/new` 平滑轉導至首頁派工模式（保留 ?cwd= / ?model= / ?prompt= 等預填參數） */
function LegacyNewRedirect() {
  const { search } = useLocation();
  const next = new URLSearchParams(search);
  if (!next.has("mode")) next.set("mode", "dispatch");
  return <Navigate to={`/?${next.toString()}`} replace />;
}

/** 首次啟動：都沒有 key、這個瀏覽器沒有略過或走完過引導 → 打開首頁就導到 /welcome。
 *  只帶一次：同一個分頁導過一次就不再導（按上一頁不會被拉回去）；略過或走完記在 localStorage，之後都不帶。 */
function useWelcomeRedirect(): void {
  const noKey = useSettings(selectNoKey);
  const { pathname } = useLocation();
  const navigate = useNavigate();
  useEffect(() => {
    if (pathname !== "/" || noKey !== true) return;
    try {
      if (localStorage.getItem(WELCOME_KEY)) return;
      if (sessionStorage.getItem(WELCOME_KEY)) return;
      sessionStorage.setItem(WELCOME_KEY, "shown");
    } catch {
      return;
    }
    navigate("/welcome", { replace: true });
  }, [pathname, noKey, navigate]);
}

function NotFound() {
  return (
    <section className="wrap" style={{ padding: "40px 0" }}>
      <h1 className="f-kai" style={{ fontSize: "var(--fs-h2)", margin: 0 }}>
        沒有這一頁
      </h1>
      <p style={{ color: "var(--ink-70)" }}>可由頂欄前往派工、聊天、生成、作品、費用、模型或設定。</p>
    </section>
  );
}
