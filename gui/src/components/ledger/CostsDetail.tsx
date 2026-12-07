import { useEffect, useMemo, useState } from "react";
import { api } from "@/api/client";
import type { CostPeriod, Costs, CostsQuery } from "@/api/types";
import { useBoard } from "@/store/board";
import { CallsLedgerCard, FOOT_NOTE, RunsLedgerCard, useRunsLedger } from "./Ledgers";
import { dayAxis, today } from "./ledger";
import CallInspector from "./CallInspector";

/* /costs 頁的兩本帳：並排（.costs-page），每本各自提供分段切換（派工帳：Agent／模型／日期；呼叫帳：模態／模型／日期），
   不再將逐日明細垂直堆疊在模型清單下方。 */

export interface CostsDetailProps {
  query: CostsQuery;
}

const PERIOD_ZH: Record<CostPeriod, string> = {
  today: "今日",
  month: "本月",
  "7d": "近 7 天",
  "30d": "近 30 天",
  "90d": "近 90 天",
  all: "全部紀錄",
  custom: "自訂區間",
};

export default function CostsDetail({ query }: CostsDetailProps) {
  const storeCosts = useBoard((s) => s.costs);
  const [costs, setCosts] = useState<Costs | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    if (query.period === "custom" && (!query.start || !query.end || query.start > query.end)) return;
    let alive = true;
    api
      .costs(query)
      .then((c) => {
        if (!alive) return;
        setCosts(c);
        setErr(null);
      })
      .catch((e: unknown) => {
        if (alive) setErr(e instanceof Error ? e.message : String(e));
      });
    return () => {
      alive = false;
    };
  }, [query.period, query.days, query.start, query.end, storeCosts]);

  const effectiveDays = costs?.days ?? query.days ?? (query.period === "all" ? 0 : 30);
  const { ledger, estimated, sampleN } = useRunsLedger(costs, effectiveDays);
  const endDay = costs?.end_date || query.end || today();
  const axis = useMemo(() => dayAxis(endDay, costs?.days ?? query.days ?? 30), [endDay, costs?.days, query.days]);

  const rangeLabel = useMemo(() => {
    if (!costs) return query.period ? PERIOD_ZH[query.period] : "30 天";
    if (costs.period === "custom" && costs.start_date && costs.end_date) {
      return `${costs.start_date} ～ ${costs.end_date}`;
    }
    if (costs.period === "all" && costs.start_date && costs.end_date) {
      return `${costs.start_date} 起全部`;
    }
    if (costs.period && costs.period in PERIOD_ZH) {
      return PERIOD_ZH[costs.period as CostPeriod];
    }
    return `${costs.days} 天`;
  }, [costs, query.period]);

  return (
    <div className="costs-page">
      <section className="costs" aria-label="派工帳">
        <RunsLedgerCard ledger={ledger} axis={axis} estimated={estimated} sampleN={sampleN} interactive rangeLabel={rangeLabel} />
      </section>
      <section className="costs" aria-label="聊天・生成帳">
        <CallsLedgerCard costs={costs} axis={axis} interactive rangeLabel={rangeLabel} />
        {err && (
          <div className="warn">
            <b>未能讀取費用</b>：{err}
          </div>
        )}
      </section>
      <div className="full">
        <CallInspector />
      </div>
      <div className="full">
        <div className="split">口徑不同　分開列計</div>
        <p className="foot-note">{FOOT_NOTE}</p>
      </div>
    </div>
  );
}
