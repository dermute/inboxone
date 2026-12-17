import { isMailList, mailKeys, type MessageFilters } from "./mailKeys";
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
  if (!isMailList(key) && key[0] !== mailKeys.jobs[0]) return false;
  if (event.type === "snapshot" || event.type === "folders") return true;
  if (event.type !== "folder") return false;
  const filters = typeof key[1] === "object" && key[1] !== null ? key[1] as MessageFilters : {};
  if (key[0] === mailKeys.jobs[0] && (event.removed_only || (event.flags_only && !filters.unreadOnly))) {
    return false;
  }
  if (filters.accountId != null && event.account_id != null && filters.accountId !== event.account_id) return false;
  if (filters.folderId != null) return event.folder_id == null || filters.folderId === event.folder_id;
  if (filters.allFolders) return true;
  const folder = accounts.flatMap((account) => account.folders).find((item) => item.id === event.folder_id);
  return folder?.is_inbox ?? true;
}
