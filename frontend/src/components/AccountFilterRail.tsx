import { useState } from "react";
import { Link } from "react-router-dom";

import type { Account } from "../api/types";
import { inboxUnreadCount } from "../api/inboxes";
import { ChevronRightIcon, MailIcon } from "./icons";
import InstallAppButton from "./InstallAppButton";
import NotificationToggle from "./NotificationToggle";
import ThemeToggle from "./ThemeToggle";

function UnreadBadge({ count }: { count: number }) {
  if (count <= 0) return null;
  return (
    <span aria-label={`${count} unread`} className="glass-badge ml-auto shrink-0">
      {count}
    </span>
  );
}

export default function AccountFilterRail({
  accounts,
  selectedAccountId,
  selectedFolderId,
  onSelect,
  onSelectFolder,
  onNavigate,
}: {
  accounts: Account[];
  selectedAccountId: number | null;
  selectedFolderId: number | null;
  onSelect: (id: number | null) => void;
  onSelectFolder: (accountId: number, folderId: number | null) => void;
  /* Called after any navigation choice - lets the mobile drawer close itself. */
  onNavigate?: () => void;
}) {
  const [expanded, setExpanded] = useState<Record<number, boolean>>({});

  function select(id: number | null) {
    onSelect(id);
    onNavigate?.();
  }

  function selectFolder(accountId: number, folderId: number | null) {
    onSelectFolder(accountId, folderId);
    onNavigate?.();
  }

  return (
    <div className="glass-panel flex h-full w-full shrink-0 flex-col overflow-hidden">
      <div className="flex items-center gap-2.5 px-4 py-4">
        <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-indigo-700 text-white dark:bg-indigo-300 dark:text-indigo-950">
          <MailIcon className="size-4" aria-hidden="true" />
        </span>
        <h1 className="text-base font-semibold tracking-tight">inboxone</h1>
      </div>
      <nav aria-label="Accounts and folders" className="flex-1 overflow-y-auto px-2 pb-2">
        <button
          onClick={() => select(null)}
          aria-current={selectedAccountId === null ? "page" : undefined}
          className={`mb-1 flex w-full rail-target items-center rounded-lg px-3 py-2 text-sm transition-colors ${
            selectedAccountId === null
              ? "glass-selected font-medium"
              : "text-gray-700 glass-hover dark:text-gray-300"
          }`}
        >
          All inboxes
          <UnreadBadge count={accounts.reduce((sum, account) => sum + inboxUnreadCount(account), 0)} />
        </button>
        {accounts.map((account) => {
          const isExpanded = !!expanded[account.id];
          const unread = inboxUnreadCount(account);
          return (
            <div key={account.id} className="mb-1">
              <div
                className={`flex w-full items-center gap-1 rounded-lg pr-2 text-sm transition-colors ${
                  selectedAccountId === account.id && selectedFolderId === null
                    ? "glass-selected font-medium"
                    : "text-gray-700 glass-hover dark:text-gray-300"
                }`}
              >
                <button
                  onClick={() =>
                    setExpanded((e) => ({ ...e, [account.id]: !e[account.id] }))
                  }
                  title={isExpanded ? "Collapse folders" : "Expand folders"}
                  aria-label={`${isExpanded ? "Collapse" : "Expand"} folders for ${account.name}`}
                  aria-expanded={isExpanded}
                  className="rail-icon grid shrink-0 place-items-center rounded-lg p-2 text-gray-500 hover:text-gray-700 dark:text-gray-400 dark:hover:text-gray-200"
                >
                  <ChevronRightIcon
                    className={`h-3 w-3 transition-transform ${isExpanded ? "rotate-90" : ""}`}
                  />
                </button>
                <button
                  onClick={() => select(account.id)}
                  aria-current={selectedAccountId === account.id && selectedFolderId === null ? "page" : undefined}
                  title={account.name}
                  className="rail-target flex min-w-0 flex-1 items-center gap-2 py-2 text-left"
                >
                  <span
                    className="h-2.5 w-2.5 shrink-0 rounded-full"
                    style={{ backgroundColor: account.color, color: account.color }}
                  />
                  <span className="truncate">{account.name}</span>
                </button>
                <UnreadBadge count={unread} />
              </div>
              {isExpanded && (
                <div className="ml-6 mt-0.5 space-y-0.5">
                  {account.folders.map((folder) => (
                    <button
                      key={folder.id}
                      onClick={() => selectFolder(account.id, folder.id)}
                      aria-current={selectedFolderId === folder.id ? "page" : undefined}
                      title={folder.display_name || folder.imap_path}
                      className={`rail-target flex w-full items-center gap-2 rounded-lg px-3 py-1.5 text-sm transition-colors ${
                        selectedFolderId === folder.id
                          ? "glass-selected font-medium"
                          : "text-gray-600 glass-hover dark:text-gray-400"
                      }`}
                    >
                      <span className="truncate">{folder.display_name || folder.imap_path}</span>
                      {folder.is_inbox && <span className="sr-only">Included in inbox</span>}
                      <UnreadBadge count={folder.unread_count} />
                    </button>
                  ))}
                  {account.folders.length === 0 && (
                    <p className="px-3 py-1 text-xs text-gray-600 dark:text-gray-300">No folders synced</p>
                  )}
                </div>
              )}
            </div>
          );
        })}
      </nav>
      <div className="glass-divider space-y-2 border-t p-2">
        <div className="flex flex-wrap gap-2">
          <div className="flex-[1_0_auto]">
            <ThemeToggle />
          </div>
          <div className="flex-1">
            <NotificationToggle />
          </div>
        </div>
        <InstallAppButton />
        <Link
          to="/settings/accounts"
          onClick={onNavigate}
          className="glass-hover rail-target flex items-center rounded-lg px-3 py-2 text-sm text-(--ui-muted)"
        >
          Settings
        </Link>
      </div>
    </div>
  );
}
