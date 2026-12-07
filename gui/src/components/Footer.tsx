import { Link } from "react-router-dom";
import { useNoProvider } from "@/components/NoProviderNotice";
import { useBoard } from "@/store/board";

/* footer：daemon 狀態（真資料，來自 /api/status 與 WS 連線狀態）。
   S 段沒有狀態列，同樣的內容（StatusBits）放進底部分頁列的「更多」單子。 */

/** 狀態列的內容：daemon、pid、port、在線模型、執行中、key 提醒（s＝放在「更多」單子裡的精簡版） */
export function StatusBits({ s }: { s?: boolean }) {
  const status = useBoard((st) => st.status);
  const { none } = useNoProvider();
  const socket = useBoard((st) => st.socket);
  const live = useBoard((st) => st.status?.live_runs ?? 0);
  const online = status ? Object.values(status.discovery).reduce((a, d) => a + (d.models || 0), 0) : null;
  const dot = socket === "open" ? "on" : socket === "connecting" ? "" : "off";
  return (
    <>
      <span>
        <span className={`dot ${dot}`} />
        本機服務{" "}
        <span className="v">{status ? `v${status.version} · 運行 ${Math.round(status.uptime_s / 3600)} 小時` : socket === "open" ? "連線中" : "離線"}</span>
      </span>
      {s ? null : (
        <span className="x-m">
          pid <span className="v n">{status?.pid ?? "—"}</span>
        </span>
      )}
      <span>
        port <span className="v n">{status?.port ?? "—"}</span>
      </span>
      <span>
        在線模型 <span className="v n">{online ?? "—"}</span>
      </span>
      <span>
        進行中 <span className="v n">{live}</span>
      </span>
      {none ? (
        <Link className="v" to="/settings?sec=s-keys" title="到設定頁貼上第一把 key（不用重啟）">
          <b>尚未設定 API key</b>
        </Link>
      ) : null}
      {s ? (
        <span>
          連線 <span className="v">{socket === "open" ? "即時" : socket === "connecting" ? "重連中…" : "中斷"}</span>
        </span>
      ) : null}
    </>
  );
}

export default function Footer() {
  const status = useBoard((s) => s.status);
  const socket = useBoard((s) => s.socket);
  return (
    <footer className="foot wrap">
      <StatusBits />
      <span className="r">
        <span className="v">{socket === "open" ? "即時連線" : socket === "connecting" ? "重新連線中…" : "連線中斷"}</span>
        {status ? (
          <span className="x-m">
            {" "}
            · 累計 <span className="v n">{status.store.runs}</span> 筆委託
          </span>
        ) : null}
      </span>
    </footer>
  );
}
