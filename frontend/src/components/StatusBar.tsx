import { activityLabel, useActivityStore, visibleWork } from "../store/activityStore";
import ConnectionStatus from "./ConnectionStatus";
import { useConnections, useTriggerSync } from "../api/useSync";
import { useAuth } from "../api/useAuth";
import { toast } from "../store/toastStore";

export default function StatusBar() {
  const { logout } = useAuth();
  const refresh = useTriggerSync();
  const connections = useConnections();
  const local = useActivityStore((s) => s.local);
  const server = useActivityStore((s) => s.server);
  const work = visibleWork(local, server);
  const label = work.length > 0 ? activityLabel(work[0], connections.data?.accounts) : "";
  return (
    <footer aria-label="Application status" className="app-status glass-divider flex shrink-0 items-center gap-1.5 border-t px-2 pt-1 text-xs sm:px-3"
      style={{ paddingBottom: "max(0.25rem, env(safe-area-inset-bottom))" }}>
      <ConnectionStatus showLabel={work.length === 0} />
      <div role="status" aria-live="polite" aria-atomic="true" className="flex min-w-0 flex-1 items-center gap-2">
        {work.length > 0 && <>
          <span aria-hidden="true" className="h-3 w-3 shrink-0 animate-spin rounded-full border-2 border-current border-r-transparent motion-reduce:animate-none" />
          <span className="truncate" title={label}>{label}</span>
          {work.length > 1 && <span className="shrink-0">+{work.length - 1} more</span>}
        </>}
      </div>
      <button type="button" className="glass-button shrink-0 px-2 py-1.5 text-xs sm:px-3" disabled={refresh.isPending}
        onClick={() => refresh.mutate(undefined, {
          onError: (error) => toast(error instanceof Error ? error.message : "Could not request refresh"),
        })}>
        Refresh all
      </button>
      <button type="button" className="glass-button shrink-0 px-2 py-1.5 text-xs sm:px-3" disabled={logout.isPending}
        onClick={() => logout.mutate(undefined, {
          onError: () => toast("Could not sign out. Try again."),
        })}>
        Sign out
      </button>
    </footer>
  );
}
