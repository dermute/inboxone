import { mailKeys } from "./mailKeys";
import type { QueryClient } from "@tanstack/react-query";

import { cancelMailboxQueue } from "../store/mailQueue";
import { useUiStore } from "../store/uiStore";
import { affectsMailQuery } from "./mailEvents";
import type { Account, MessageDetail } from "./types";

const handled = new WeakMap<QueryClient, Map<number, number>>();

export function mailboxReplaced(cache: QueryClient, accountId: number, revision: number) {
  const revisions = handled.get(cache) ?? new Map<number, number>();
  if ((revisions.get(accountId) ?? 0) >= revision) return;
  revisions.set(accountId, revision);
  handled.set(cache, revisions);

  cancelMailboxQueue(accountId);
  const ui = useUiStore.getState();
  const detail = cache.getQueryData<MessageDetail>(mailKeys.detail(ui.selectedMessageId));
  if (ui.selectedAccountId === accountId ||
    (ui.selectedAccountId === null && (!detail || detail.account_id === accountId))) {
    useUiStore.setState({ selectedFolderId: null, selectedMessageId: null });
  }
  if (ui.compose.open) {
    const source = cache.getQueryData<MessageDetail>(mailKeys.detail(ui.compose.sourceMessageId));
    if (ui.compose.defaultAccountId === accountId || !source || source.account_id === accountId) {
      ui.closeCompose();
    }
  }

  const accounts = cache.getQueryData<Account[]>(mailKeys.accounts) ?? [];
  const event = { type: "folder", account_id: accountId };
  cache.removeQueries({ predicate: (query) => {
    const key = query.queryKey;
    if (key[0] === mailKeys.messages[0] && key[1] === "detail") {
      const row = query.state.data as MessageDetail | undefined;
      return !row || row.account_id === accountId;
    }
    return false;
  } });
  void cache.resetQueries({ predicate: (query) => {
    const key = query.queryKey;
    return affectsMailQuery(key, event, accounts) ||
      (key[0] === mailKeys.accounts[0] && key[1] === accountId);
  } });
  void cache.invalidateQueries({ queryKey: mailKeys.accounts });
  void cache.invalidateQueries({ queryKey: ["connections"] });
}
