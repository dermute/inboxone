import * as Dialog from "@radix-ui/react-dialog";
import { useMutation } from "@tanstack/react-query";
import { api } from "../api/client";
import { useLiveSync } from "../api/liveSync";
import { activityLabel, useActivityStore, visibleWork } from "../store/activityStore";
import { useConnections, useTriggerSync } from "../api/useSync";

const colors: Record<string, string> = { green: "bg-green-500", yellow: "bg-yellow-500",
  red: "bg-red-500", neutral: "bg-gray-400" };
const accountStatuses = new Map([
  ["green", { label: "OK", color: colors.green }],
  ["yellow", { label: "Warning", color: colors.yellow }],
  ["red", { label: "Error", color: colors.red }],
]);
const unknownStatus = { label: "Unknown", color: colors.neutral };
function date(value?: string) {
  if (!value) return "Never";
  // SQLite stores UTC timestamps without an offset.
  return new Date(/Z$|[+-]\d\d:\d\d$/.test(value) ? value : value + "Z").toLocaleString();
}
export default function ConnectionStatus({ showLabel = false }: { showLabel?: boolean }) {
  const local = useActivityStore((s) => s.local);
  const server = useActivityStore((s) => s.server);
  const work = visibleWork(local, server);
  const connected = useLiveSync((s) => s.connected);
  const query = useConnections();
  const refresh = useTriggerSync();
  const minutes = (query.data?.refresh_seconds ?? 900) / 60;
  const intervalLabel = `${minutes} ${minutes === 1 ? "minute" : "minutes"}`;
  const retry = useMutation({ mutationFn: (id: number) =>
    api.post(`/api/sync/retry?account_id=${id}`), onSuccess: () => query.refetch() });
  const health = query.data?.health === "neutral" ? "neutral" :
    query.data?.health === "red" ? "red" : !connected ? "yellow" : query.data?.health ?? "yellow";
  const label = health === "neutral" ? "No active accounts" : health === "green" ? "Connected" :
    health === "red" ? "Connection error" : "Connecting or polling";
  return (
    <Dialog.Root>
      <Dialog.Trigger asChild>
        <button className="glass-hover flex items-center gap-2 rounded-lg px-1.5 py-2 text-xs"
          title={label} aria-label={`Connection status: ${label}`}>
          <span className={`h-2.5 w-2.5 shrink-0 rounded-full ${colors[health]}`} />
          <span className={showLabel ? "text-left leading-tight" : "sr-only"}>{label}</span>
        </button>
      </Dialog.Trigger>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-50 drawer-overlay" />
        <Dialog.Content className="glass-panel fixed left-1/2 top-1/2 z-50 max-h-[85dvh] w-[min(95vw,40rem)] -translate-x-1/2 -translate-y-1/2 overflow-y-auto p-6">
          <div className="flex items-center justify-between gap-3">
            <Dialog.Title className="text-lg font-semibold">Connection status</Dialog.Title>
            <Dialog.Close className="glass-button">Close</Dialog.Close>
          </div>
          <Dialog.Description className="my-3 text-sm">
            {label}. Scheduled refreshes run every {intervalLabel}.
          </Dialog.Description>
          {!connected && <p className="mb-3 text-sm text-amber-800 dark:text-amber-300">Live updates disconnected. Cached mail checks every 60 seconds; activity checks every 2 seconds while visible. Server refreshes run every {intervalLabel}.</p>}
          {work.length > 0 && <section aria-label="Ongoing activity" className="glass-card mb-3 p-3 text-sm">
            <h2 className="mb-2 font-semibold">Ongoing activity</h2>
            <ul className="space-y-1">{work.map((item) => <li key={item.id}>
              {activityLabel(item, query.data?.accounts)}{item.state === "queued" ? " (queued)" : ""}
            </li>)}</ul>
          </section>}
          {query.isError && <p role="alert">Could not load connection details.</p>}
          {query.data?.accounts.map((account) => {
            const status = accountStatuses.get(account.health) ?? unknownStatus;
            return (
              <details key={account.account_id} className="glass-card mb-3 text-sm">
                <summary className="cursor-pointer rounded-lg px-3 py-2">
                  <span className="ml-1 inline-flex w-[calc(100%_-_1.25rem)] items-center gap-2 align-middle">
                    <span aria-hidden="true" className="h-2.5 w-2.5 shrink-0 rounded-full"
                      style={{ backgroundColor: account.color }} />
                    <span className="min-w-0 flex-1 break-words font-semibold">{account.name}</span>
                    <span className="inline-flex shrink-0 items-center gap-1.5">
                      <span aria-hidden="true" className={`h-2 w-2 rounded-full ${status.color}`} />
                      {status.label}
                    </span>
                  </span>
                </summary>
                <div className="glass-divider space-y-2 border-t p-3">
                  <div className="flex justify-end">
                    <button className="glass-button" disabled={retry.isPending}
                      onClick={() => retry.mutate(account.account_id)}>Retry</button>
                  </div>
                  {account.error && <p>{account.error} · {date(account.error_at)}</p>}
                  {account.folders.map((folder) => (
                    <div key={folder.folder_id} className="glass-divider border-t pt-2">
                      <p>{folder.name} · {folder.state} · {folder.mode === "idle" ? "IMAP IDLE" : folder.mode === "polling" ? `${intervalLabel} polling fallback` : "Scheduled refresh"}</p>
                      <p className="text-xs">Last successful sync: {date(folder.last_success)}</p>
                      {(folder.sync_error || folder.error) && <p className="text-xs text-red-700 dark:text-red-300">{folder.sync_error || folder.error} · {date(folder.sync_error_at || folder.error_at)}</p>}
                      {folder.next_retry && <p className="text-xs">Next connection attempt: {date(folder.next_retry)}</p>}
                    </div>
                  ))}
                </div>
              </details>
            );
          })}
          {(retry.isError || refresh.isError) && <p role="alert">Could not request refresh. Please try again.</p>}
          <button className="glass-button-primary" disabled={refresh.isPending}
            onClick={() => refresh.mutate(undefined)}>Refresh all</button>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
