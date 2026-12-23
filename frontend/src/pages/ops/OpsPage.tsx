import { Activity, BookOpen, LockKeyhole, LogOut } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { AdminLogin } from "../../components/AdminLogin";
import { Badge, Button, ButtonLink, Card, EmptyState, PageHeader } from "../../components/ui";
import { ApiError, api } from "../../lib/api";
import { shortId } from "../../lib/format";
import { usePolling } from "../../lib/hooks";
import { useSession } from "../../lib/session";
import { AutopilotCard } from "./AutopilotCard";
import { BonusFeaturesCard } from "./BonusFeaturesCard";
import { DelaysCard } from "./DelaysCard";
import { DispatchDrawer } from "./DispatchDrawer";
import { DispatchFeedCard } from "./DispatchFeedCard";
import { cityKeyOf, fleet, useFleet } from "./fleet";
import { KpiRow } from "./KpiRow";
import { LiveMapCard } from "./LiveMapCard";
import { SafetyCard } from "./SafetyCard";
import { SurgeCard } from "./SurgeCard";

function SignInGate() {
  return (
    <div className="mx-auto max-w-md">
      <PageHeader
        eyebrow="Operations"
        title="Ops dashboard"
        description="Live city map, dispatch safety checks, delay reasons and surge. Sign in with the admin account configured on the server."
      />
      <AdminLogin showDashboardLink={false} />
    </div>
  );
}

function Dashboard({ token, email }: { token: string; email: string }) {
  const { city, resetCity, logoutAdmin, actorById } = useSession();
  const fleetState = useFleet();
  const cityKey = city ? cityKeyOf(city) : null;
  const [resetNonce, setResetNonce] = useState(0);
  const pollKey = `${token}:${resetNonce}`;

  const stats = usePolling(() => api.ops.stats(token), 3000, pollKey);
  const invariants = usePolling(() => api.ops.invariants(token), 5000, pollKey);
  const riders = usePolling(() => api.ops.ridersOnline(token), 2000, pollKey);
  const surge = usePolling(city ? () => api.ops.surge(token, city.center) : null, 3000, `${pollKey}:${cityKey}`);
  const dispatches = usePolling(() => api.ops.dispatches(token, 25), 2000, pollKey);
  const config = usePolling(() => api.ops.config(token), 30000, pollKey);
  const [explainOrderId, setExplainOrderId] = useState<string | null>(null);
  const closeExplainer = useCallback(() => setExplainOrderId(null), []);
  const handleReset = useCallback(() => {
    setExplainOrderId(null);
    resetCity();
    setResetNonce((n) => n + 1);
  }, [resetCity]);

  // The autopilot drives a specific city; if that city was reset, stop driving its actors.
  useEffect(() => {
    if (fleetState.running && fleetState.cityKey !== cityKey) fleet.stop();
  }, [fleetState.running, fleetState.cityKey, cityKey]);

  if (stats.error instanceof ApiError && stats.error.status === 401) {
    return (
      <Card>
        <EmptyState
          icon={LockKeyhole}
          title="Your admin session has expired"
          description="Sign in again to keep monitoring the city."
          action={<Button onClick={logoutAdmin}>Sign in again</Button>}
        />
      </Card>
    );
  }

  const riderName = (id: string) => actorById(id)?.name ?? `Rider ${shortId(id)}`;

  return (
    <div>
      <PageHeader
        eyebrow="Operations"
        title="Ops dashboard"
        description="Everything the dispatch system is doing right now, refreshed live."
        actions={
          <>
            <ButtonLink to="/docs" external size="sm" icon={BookOpen}>
              API docs
            </ButtonLink>
            <ButtonLink to="/metrics" external size="sm" icon={Activity}>
              Metrics
            </ButtonLink>
            <Badge tone="slate">{email}</Badge>
            <Button variant="ghost" size="sm" icon={LogOut} onClick={logoutAdmin}>
              Sign out
            </Button>
          </>
        }
      />

      <KpiRow stats={stats.data} offlineAfterSeconds={config.data?.dispatch.rider_offline_after_seconds} />

      <div className="mt-6">
        <BonusFeaturesCard config={config.data} error={config.error} surge={surge.data} offers={dispatches.data?.offers ?? null} />
      </div>

      <div className="mt-6 grid grid-cols-1 gap-6 lg:grid-cols-3">
        <div className="min-w-0 space-y-6 lg:col-span-2">
          <LiveMapCard
            city={city}
            riders={riders.data?.riders ?? null}
            ridersError={riders.error}
            bots={fleetState.running ? fleetState.riders : []}
            riderName={riderName}
          />
          <DispatchFeedCard
            offers={dispatches.data?.offers ?? null}
            error={dispatches.error}
            timeoutSeconds={config.data?.dispatch.offer_timeout_seconds}
            riderName={riderName}
            onSelectOrder={setExplainOrderId}
          />
          <DelaysCard token={token} onSelectOrder={setExplainOrderId} />
        </div>
        <div className="min-w-0 space-y-6">
          <SafetyCard invariants={invariants.data} error={invariants.error} />
          {city && <SurgeCard surge={surge.data} error={surge.error} areaName={city.name} threshold={config.data?.surge.threshold} />}
          <AutopilotCard city={city} token={token} onReset={handleReset} />
        </div>
      </div>

      {explainOrderId && <DispatchDrawer token={token} orderId={explainOrderId} riderName={riderName} onClose={closeExplainer} />}
    </div>
  );
}

export function OpsPage() {
  const { admin } = useSession();
  if (!admin) return <SignInGate />;
  return <Dashboard token={admin.token} email={admin.email} />;
}
