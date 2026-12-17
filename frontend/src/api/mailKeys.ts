export interface MessageFilters {
  accountId?: number | null;
  folderId?: number | null;
  unreadOnly?: boolean;
  search?: string;
  allFolders?: boolean;
}

export const mailKeys = {
  accounts: ["accounts"] as const,
  accountFolders: (id: number | null) => ["accounts", id, "folders"] as const,
  messages: ["messages"] as const,
  local: (filters: MessageFilters, membership: string) => ["messages", filters, membership] as const,
  detail: (id: number | null) => ["messages", "detail", id] as const,
  recentUnread: (membership: string) => ["messages", "recent-unread", membership] as const,
  jobs: ["mailbox-query"] as const,
  job: (filters: MessageFilters, membership: string) => ["mailbox-query", filters, membership] as const,
  pages: (filters: MessageFilters) => ["mailbox-pages", filters] as const,
  jobPages: (filters: MessageFilters, id: string | undefined) => ["mailbox-pages", filters, id] as const,
};

export function isMailList(key: readonly unknown[]) {
  return key[0] === "mailbox-pages" || (key[0] === mailKeys.messages[0] && key[1] !== "detail");
}
