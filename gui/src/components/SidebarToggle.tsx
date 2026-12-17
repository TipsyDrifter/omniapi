import { useEffect } from "react";
import { useTier } from "@/lib/rwd";
import { toggleSideCollapsed, useSideCollapsed } from "@/themes";

/* 派工與聊天工作台共用的側邊欄收合／展開鈕與 Ctrl/Cmd + B 快捷鍵。
   不使用任何 emoji，以純幾何雙欄線條圖示隨三套主題切換框線語彙。 */

export function useSidebarShortcut(): void {
  const tier = useTier();
  useEffect(() => {
    if (tier === "s") return;
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === "b") {
        e.preventDefault();
        toggleSideCollapsed();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [tier]);
}

export interface SidebarToggleProps {
  /** 收起時若有背景執行中任務，可在圖示旁附上動態小標 */
  liveCount?: number;
  className?: string;
}

export default function SidebarToggle({ liveCount = 0, className }: SidebarToggleProps) {
  const [collapsed, , toggle] = useSideCollapsed();
  const label = collapsed ? "展開側邊欄 (Ctrl+B)" : "收合側邊欄 (Ctrl+B)";
  return (
    <button
      type="button"
      className={`rail-btn${collapsed ? " is-collapsed" : ""}${className ? ` ${className}` : ""}`}
      onClick={toggle}
      title={label}
      aria-label={label}
      aria-expanded={!collapsed}
    >
      <span className="rail-ico" aria-hidden="true" />
      {collapsed && liveCount > 0 ? (
        <span className="rail-live n" title={`${liveCount} 筆正在執行`}>
          <span className="drum" aria-hidden="true" />
          {liveCount}
        </span>
      ) : null}
    </button>
  );
}
