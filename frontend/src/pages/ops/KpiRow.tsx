import { Bike, CheckCircle2, Clock, PackageSearch, Timer } from "lucide-react";
import { Stat } from "../../components/ui";
import { seconds } from "../../lib/format";
import type { OpsStats } from "../../lib/types";

const TERMINAL = new Set(["DELIVERED", "CANCELLED"]);

/** Headline numbers from GET /api/ops/stats. Shows placeholders until the first response arrives. */
export function KpiRow({ stats, offlineAfterSeconds }: { stats: OpsStats | null; offlineAfterSeconds?: number }) {
  const byStatus = stats?.orders_by_status ?? {};
  const total = Object.values(byStatus).reduce((sum, n) => sum + n, 0);
  const active = Object.entries(byStatus)
    .filter(([status]) => !TERMINAL.has(status))
    .reduce((sum, [, n]) => sum + n, 0);
  const placeholder = "-";

  return (
    <div className="grid grid-cols-2 gap-4 lg:grid-cols-5">
      <Stat
        label="Orders"
        value={stats ? total : placeholder}
        hint={stats ? `${active} in progress` : "Loading"}
        icon={PackageSearch}
        tone="brand"
      />
      <Stat
        label="Delivered"
        value={stats ? (byStatus.DELIVERED ?? 0) : placeholder}
        hint={stats ? `${byStatus.CANCELLED ?? 0} cancelled` : "Loading"}
        icon={CheckCircle2}
        tone="green"
      />
      <Stat
        label="Riders online"
        value={stats ? stats.riders_online : placeholder}
        hint={offlineAfterSeconds ? `Pinged in the last ${offlineAfterSeconds}s` : "Pinged recently"}
        icon={Bike}
        tone="blue"
      />
      <Stat
        label="Ready to assigned"
        value={stats ? seconds(stats.avg_seconds.ready_to_assigned) : placeholder}
        hint="Average dispatch time"
        icon={Timer}
        tone="violet"
      />
      <Stat
        label="Assigned to delivered"
        value={stats ? seconds(stats.avg_seconds.assigned_to_delivered) : placeholder}
        hint="Average delivery leg"
        icon={Clock}
        tone="amber"
      />
    </div>
  );
}
