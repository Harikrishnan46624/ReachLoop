// Platform > Controls & health: the platform-wide pause switches, language-model tracing, and
// whether the database, cache, worker, calls, messages and webhooks are healthy.

import { useQuery } from "@tanstack/react-query";
import { platformApi, platformKeys, usePlatformOverview } from "../../api/platform";
import { ErrorBox } from "../../components/feedback";
import { PageHeader, Spinner } from "../../components/ui";
import { ControlsPanel, HealthPanel, TracingPanel } from "./parts";

export function PlatformControls() {
  const overview = usePlatformOverview();
  const health = useQuery({
    queryKey: [...platformKeys.all, "health"],
    queryFn: platformApi.health,
    refetchInterval: 30_000,
  });
  const tracing = useQuery({ queryKey: platformKeys.tracing, queryFn: platformApi.tracing });

  return (
    <>
      <PageHeader
        title="Controls & health"
        description="Stop calls or WhatsApp for every workspace at once, and check the platform is working. Health refreshes every 30 seconds."
      />
      <div className="space-y-8">
        {overview.isLoading ? (
          <Spinner />
        ) : overview.data ? (
          <ControlsPanel controls={overview.data.controls} />
        ) : (
          <ErrorBox error={overview.error} />
        )}
        {tracing.isLoading ? (
          <Spinner />
        ) : tracing.data ? (
          <TracingPanel tracing={tracing.data} />
        ) : (
          <ErrorBox error={tracing.error} />
        )}
        <section aria-labelledby="health-title">
          <h2 id="health-title" className="mb-3 text-[15px] font-semibold text-ink">
            Health
          </h2>
          {health.isLoading ? (
            <Spinner label="Checking" />
          ) : health.data ? (
            <HealthPanel health={health.data} />
          ) : (
            <ErrorBox error={health.error} />
          )}
        </section>
      </div>
    </>
  );
}
