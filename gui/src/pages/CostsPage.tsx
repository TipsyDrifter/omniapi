import { useMemo, useState } from "react";
import type { CostPeriod, CostsQuery } from "@/api/types";
import { CostsDetail } from "@/components/ledger";
import { today } from "@/components/ledger/ledger";

const PERIODS: { id: CostPeriod; label: string }[] = [
  { id: "today", label: "今日" },
  { id: "month", label: "本月" },
  { id: "7d", label: "7 天" },
  { id: "30d", label: "30 天" },
  { id: "90d", label: "90 天" },
  { id: "all", label: "全部" },
  { id: "custom", label: "自訂" },
];

function daysAgoIso(days: number): string {
  const end = new Date(`${today()}T00:00:00Z`);
  end.setUTCDate(end.getUTCDate() - days);
  return end.toISOString().slice(0, 10);
}

/* 費用頁 `/costs`：兩本帳並排＋分段子視圖（Agent／模態／模型／日期）＋彈性日期區間 */
export default function CostsPage() {
  const [period, setPeriod] = useState<CostPeriod>("30d");
  const [start, setStart] = useState<string>(() => daysAgoIso(29));
  const [end, setEnd] = useState<string>(() => today());

  const query = useMemo<CostsQuery>(() => {
    if (period === "custom") return { period: "custom", start, end };
    if (period === "7d") return { period: "7d", days: 7 };
    if (period === "30d") return { period: "30d", days: 30 };
    if (period === "90d") return { period: "90d", days: 90 };
    return { period };
  }, [period, start, end]);

  const badRange = period === "custom" && start && end && start > end;

  return (
    <>
      <section className="wrap" style={{ paddingTop: 22 }}>
        <div className="sechead costs-head">
          <h2>
            <span className="ovp" data-t="Ledger">
              Ledger
            </span>
          </h2>
          <span className="zh">費用帳冊</span>
          <span className="dp-sub">派工帳與呼叫帳計價來源不同，分開列計、不合併加總</span>
          <div className="costs-range">
            <div className="sim" role="group" aria-label="期間">
              <span className="k">期間</span>
              {PERIODS.map((p) => (
                <button key={p.id} type="button" aria-pressed={period === p.id} onClick={() => setPeriod(p.id)}>
                  {p.label}
                </button>
              ))}
            </div>
            {period === "custom" ? (
              <div className="costs-custom" role="group" aria-label="自訂起迄日">
                <input type="date" className="dp-in" value={start} max={end || undefined} onChange={(e) => setStart(e.target.value)} aria-label="起日" />
                <span>～</span>
                <input type="date" className="dp-in" value={end} min={start || undefined} onChange={(e) => setEnd(e.target.value)} aria-label="迄日" />
              </div>
            ) : null}
          </div>
        </div>
        {badRange ? (
          <div className="warn" style={{ marginBottom: 12 }}>
            起日不能晚於迄日，請調整日期範圍。
          </div>
        ) : null}
      </section>
      <div className="wrap">
        <CostsDetail query={query} />
      </div>
    </>
  );
}
