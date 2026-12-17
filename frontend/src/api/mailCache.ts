import type { InfiniteData, QueryClient } from "@tanstack/react-query";
import { affectsMailQuery } from "./mailEvents";
import { isMailList, mailKeys } from "./mailKeys";
import type { Account, MessageListPage } from "./types";
import { applyCountActions, folderIds, projectRows, type Action, type QueueState } from "../store/mailProjection";

export function reconcileMailCache(queryClient: QueryClient, actions: Action[], previous: QueueState["countBases"]) {
  if (!actions.length) return previous;
  const countBases = new Map(previous);
  const accountId = actions[0].kind === "markAll" ? actions[0].accountId : actions[0].message.account_id;
  const byAccount = new Map([[accountId, actions]]);
  const patchPage = (page: MessageListPage, recentUnread: boolean): MessageListPage => {
    const rows = projectRows(page.items, byAccount);
    return { ...page, items: recentUnread ? rows.filter((row) => !row.is_seen) : rows };
  };
  const affected = new Set(actions.flatMap(folderIds));
  const accounts = queryClient.getQueryData<Account[]>(mailKeys.accounts) ?? [];
  const queries = queryClient.getQueriesData<MessageListPage | InfiniteData<MessageListPage>>({
    predicate: (query) => isMailList(query.queryKey) && [...affected].some((folder_id) =>
      affectsMailQuery(query.queryKey, { type: "folder", account_id: accountId, folder_id }, accounts)),
  });
  for (const [key, data] of queries) {
    if (!data) continue;
    const patch = (page: MessageListPage) => patchPage(page, key[1] === "recent-unread");
    queryClient.setQueryData(key, "pages" in data ? { ...data, pages: data.pages.map(patch) } : patch(data));
  }

  for (const id of affected) {
    const base = countBases.get(id);
    if (base) countBases.set(id, applyCountActions(id, base, actions));
  }
  queryClient.setQueryData<Account[]>(mailKeys.accounts, (accounts) => accounts?.map((account) => {
    if (account.id !== accountId) return account;
    const folders = account.folders.map((folder) => {
      const count = countBases.get(folder.id)?.count;
      return affected.has(folder.id) && count !== undefined ? { ...folder, unread_count: count } : folder;
    });
    return { ...account, folders };
  }));
  return countBases;
}
