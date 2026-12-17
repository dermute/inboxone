import type { Account } from "./types";

export interface MailEvent {
  type: string;
  account_id?: number;
  folder_id?: number;
  flags_only?: boolean;
  removed_only?: boolean;
  reset?: boolean;
  origin_query?: string;
}

// Folder metadata events never invalidate immutable message bodies.
export function affectsMailQuery(key: readonly unknown[], event: MailEvent, accounts: Account[]): boolean {
  if (!["messages", "mailbox-query", "mailbox-pages"].includes(String(key[0])) || key[1] === "detail") return false;
  if (event.type === "snapshot" || event.type === "folders") return true;
  if (event.type !== "folder") return false;
  const filters = typeof key[1] === "object" && key[1] !== null ? key[1] as {
    accountId?: number | null; folderId?: number | null; allFolders?: boolean; unreadOnly?: boolean;
  } : {};
  if (key[0] === "mailbox-query" && (event.removed_only || (event.flags_only && !filters.unreadOnly))) {
    return false;
  }
  if (filters.accountId != null && event.account_id != null && filters.accountId !== event.account_id) return false;
  if (filters.allFolders) return true;
  if (filters.folderId != null) return event.folder_id == null || filters.folderId === event.folder_id;
  const folder = accounts.flatMap((account) => account.folders).find((item) => item.id === event.folder_id);
  return folder?.is_inbox ?? true;
}
