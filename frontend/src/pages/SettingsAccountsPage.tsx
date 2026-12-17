import ThemeToggle from "../components/ThemeToggle";
import { useLayoutStore } from "../store/layoutStore";
import { useState } from "react";
import { Link } from "react-router-dom";

import {
  useAccountFolders,
  useAccounts,
  useDeleteAccount,
  useTestConnection,
  useUpdateAccountFolders,
} from "../api/useAccounts";
import AccountEditorModal from "../components/AccountEditorModal";
import ConnectionStatus from "../components/ConnectionStatus";
import ConfirmDialog from "../components/ConfirmDialog";
import Skeleton from "../components/Skeleton";
import RefreshSettings from "../components/RefreshSettings";
import type { Account } from "../api/types";

function FolderPicker({ account }: { account: Account }) {
  const { data: folders, isError, refetch } = useAccountFolders(account.id);
  const updateFolders = useUpdateAccountFolders(account.id);

  if (isError) return <button className="glass-button" onClick={() => refetch()}>Retry loading folders</button>;
  if (!folders) return <p className="text-sm text-gray-500 dark:text-gray-400">Loading folders...</p>;

  function toggle(path: string, enabled: boolean) {
    const next = folders!.map((f) => ({
      imap_path: f.imap_path,
      is_inbox: f.imap_path === path ? enabled : f.is_inbox,
    }));
    updateFolders.mutate(next);
  }

  return (
    <div className="space-y-1">
      <p className="mb-2 text-xs text-gray-600 dark:text-gray-300">
        All folders sync automatically. Choose which folders to include in inbox views.
      </p>
      {folders.length === 0 && <p className="text-sm">Folders appear after the first sync.</p>}
      {updateFolders.isError && <p role="alert" className="text-sm text-red-600">Could not save inbox choices. Please try again.</p>}
      {folders.map((f) => (
        <label key={f.id} className="flex items-center gap-2 text-sm">
          <input
            type="checkbox"
            aria-label={`Include ${f.display_name || f.imap_path} in inbox`}
            disabled={updateFolders.isPending}
            checked={f.is_inbox}
            onChange={(e) => toggle(f.imap_path, e.target.checked)}
          />
          {f.display_name || f.imap_path}
        </label>
      ))}
    </div>
  );
}

function AccountRow({ account, onEdit }: { account: Account; onEdit: (account: Account) => void }) {
  const [expanded, setExpanded] = useState(false);
  const [confirmRemove, setConfirmRemove] = useState(false);
  const deleteAccount = useDeleteAccount();
  const testConnection = useTestConnection();

  return (
    <div className="glass-card overflow-hidden">
      <div className="flex flex-wrap items-center gap-2 px-4 py-3 sm:flex-nowrap">
        <span className="h-3 w-3 shrink-0 rounded-full" style={{ backgroundColor: account.color }} />
        <div className="min-w-0 flex-1 basis-[calc(100%_-_2rem)] sm:basis-auto">
          <div className="truncate font-medium">{account.name}</div>
          <div className="truncate text-xs text-gray-500 dark:text-gray-400">
            {account.protocol === "oauth_microsoft" ? "Outlook / Microsoft 365" : account.imap_host}
          </div>
        </div>
        {account.last_sync_status && (
          <span
            className={`text-xs ${account.last_sync_status === "error" ? "font-medium text-red-600 dark:text-red-400" : "text-gray-500 dark:text-gray-400"}`}
            title={account.last_sync_error ?? undefined}
          >
            {account.last_sync_status === "error" ? "sync error" : "synced"}
          </span>
        )}
        <button onClick={() => onEdit(account)} className="glass-button px-3 py-1 text-xs">
          Edit
        </button>
        <button onClick={() => testConnection.mutate(account.id)} className="glass-button px-3 py-1 text-xs">
          Test
        </button>
        <button
          onClick={() => setExpanded((e) => !e)}
          aria-expanded={expanded}
          className="glass-button px-3 py-1 text-xs"
        >
          Inbox folders
        </button>
        <button onClick={() => setConfirmRemove(true)} className="glass-button-danger px-3 py-1 text-xs">
          Remove
        </button>
        <ConfirmDialog
          open={confirmRemove}
          onOpenChange={setConfirmRemove}
          title="Remove account"
          description={`Remove "${account.name}" and its locally synced messages? Mail on the server is not affected.`}
          confirmLabel="Remove"
          destructive
          onConfirm={() => deleteAccount.mutate(account.id)}
        />
      </div>
      {testConnection.data && testConnection.variables === account.id && (
        <div className="glass-divider border-t px-4 py-2 text-xs">
          <span
            className={
              testConnection.data.imap_ok
                ? "text-green-700 dark:text-green-400"
                : "text-red-600 dark:text-red-400"
            }
          >
            IMAP: {testConnection.data.imap_ok ? "OK" : testConnection.data.imap_error}
          </span>
          {testConnection.data.smtp_ok !== null && (
            <span
              className={`ml-4 ${testConnection.data.smtp_ok ? "text-green-700 dark:text-green-400" : "text-red-600 dark:text-red-400"}`}
            >
              SMTP: {testConnection.data.smtp_ok ? "OK" : testConnection.data.smtp_error}
            </span>
          )}
        </div>
      )}
      {expanded && (
        <div className="glass-divider border-t px-4 py-3">
          <FolderPicker account={account} />
        </div>
      )}
    </div>
  );
}

export default function SettingsAccountsPage() {
  const density = useLayoutStore((s) => s.density);
  const setDensity = useLayoutStore((s) => s.setDensity);
  const { data: accounts, isLoading } = useAccounts();
  const [modalOpen, setModalOpen] = useState(false);
  const [editingAccount, setEditingAccount] = useState<Account | null>(null);

  function openCreate() {
    setEditingAccount(null);
    setModalOpen(true);
  }

  function openEdit(account: Account) {
    setEditingAccount(account);
    setModalOpen(true);
  }

  function handleModalOpenChange(next: boolean) {
    setModalOpen(next);
    if (!next) setEditingAccount(null);
  }

  return (
    <div className="mx-auto max-w-3xl px-3 py-5 sm:px-6 sm:py-8">
      <div className="mb-6 flex items-center justify-between">
        <div>
          <Link
            to="/inbox"
            className="text-sm text-gray-600 hover:text-gray-900 hover:underline dark:text-gray-400 dark:hover:text-white"
          >
            &larr; Back to inbox
          </Link>
          <div className="flex items-center gap-2"><h1 className="mt-1 text-xl font-semibold">Accounts</h1><ConnectionStatus /></div>
        </div>
        <button onClick={openCreate} className="glass-button-primary">
          Add account
        </button>
      </div>

      <section aria-labelledby="appearance-heading" className="glass-panel mb-4 p-4">
        <h2 id="appearance-heading" className="mb-3 text-sm font-semibold">Appearance</h2>
        <div className="flex flex-wrap items-end gap-x-6 gap-y-3">
          <div className="w-36 space-y-1">
            <p className="text-xs text-(--ui-muted)">Theme</p>
            <ThemeToggle />
          </div>
          <label className="space-y-1">
            <span className="block text-xs text-(--ui-muted)">Message density</span>
            <select className="input" value={density}
              onChange={(event) => setDensity(event.target.value === "compact" ? "compact" : "comfortable")}>
              <option value="comfortable">Comfortable</option>
              <option value="compact">Compact</option>
            </select>
          </label>
        </div>
      </section>

      <RefreshSettings />

      {isLoading && (
        <div aria-label="Loading accounts" role="status" className="space-y-3">
          {Array.from({ length: 2 }, (_, i) => (
            <div key={i} className="glass-card flex items-center gap-3 px-4 py-3">
              <Skeleton className="h-3 w-3 rounded-full" />
              <div className="flex-1 space-y-2">
                <Skeleton className="h-4 w-1/3" />
                <Skeleton className="h-3 w-1/2" />
              </div>
            </div>
          ))}
        </div>
      )}

      <div className="space-y-3">
        {accounts?.map((account) => (
          <AccountRow key={account.id} account={account} onEdit={openEdit} />
        ))}
      </div>

      <AccountEditorModal open={modalOpen} onOpenChange={handleModalOpenChange} account={editingAccount} />
    </div>
  );
}
