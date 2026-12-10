import { useQuery } from "@tanstack/react-query";
import { fetchHealth, fetchWhatsAppStatus, getApiKey } from "./client";
import type { Health, WhatsAppStatus } from "./client";

// Shared queries: the shell and the dashboard placeholder read the same
// cache entries, so there is one health poll and one WhatsApp-status poll
// no matter which page is open. Retry is off globally (see App.tsx) so a
// 401 never spams; the 5 s refetch is the recovery path.
export function useHealth() {
  return useQuery<Health>({
    queryKey: ["health"],
    queryFn: fetchHealth,
    refetchInterval: 5000,
  });
}

/** True once health is known and says a key is configured on the server. */
export function authRequiredFrom(health: Health | undefined): boolean {
  return health !== undefined && health.auth_required !== false;
}

export function useWhatsAppStatus(refetchInterval = 5000) {
  const health = useHealth();
  const authRequired = authRequiredFrom(health.data);
  // Wait until health is known, and don't poll status without a key when
  // one is required — that would just collect 401s every 5 seconds.
  const enabled =
    health.data !== undefined && (!authRequired || getApiKey().trim() !== "");
  return useQuery<WhatsAppStatus>({
    queryKey: ["whatsapp-status"],
    queryFn: fetchWhatsAppStatus,
    // Same cache entry for every observer (shell pill, dashboard, connect
    // page): the connect page passes the legacy 2 s cadence while it is
    // open, everyone else keeps 5 s, and in-flight fetches are deduped —
    // one poll, never two.
    refetchInterval,
    enabled,
  });
}
