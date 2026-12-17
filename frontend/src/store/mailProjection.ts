import type { Account, MessageSummary } from "../api/types";

export type MessageIdentity = Pick<MessageSummary, "id" | "account_id" | "folder_id"> &
  Partial<Pick<MessageSummary, "is_seen">>;

export interface MarkAllTarget {
  accountId: number;
  folderId: number | null;
  folderIds: number[];
}

export type MessageAction = { message: MessageIdentity } & (
  { kind: "seen"; seen: boolean } | { kind: "delete" }
);
type MarkAllAction = MarkAllTarget & { kind: "markAll"; mailboxRevision?: number };
export type Action = MessageAction | MarkAllAction;

export interface AccountWork {
  running: Action[];
  pending: Action[];
}

interface UndoDelete {
  message: MessageIdentity;
  timer: number;
  toastId: number;
}

export interface QueueState {
  countBases: ReadonlyMap<number, CountBase>;
  accounts: ReadonlyMap<number, AccountWork>;
  undo: ReadonlyMap<number, UndoDelete>;
}

export interface CountBase {
  count: number;
  allSeen: boolean;
  seen: ReadonlyMap<number, boolean>;
}

export function isDeleting(message: MessageIdentity, state: QueueState) {
  const work = state.accounts.get(message.account_id);
  return state.undo.has(message.id) || [work?.running, work?.pending].some((actions) =>
    actions?.some((action) => action.kind === "delete" && action.message.id === message.id));
}

export function folderIds(action: Action) {
  return action.kind === "markAll" ? action.folderIds : [action.message.folder_id];
}

function hasUnreadIntent(message: MessageIdentity, state: QueueState) {
  if (isDeleting(message, state)) return false;
  const work = state.accounts.get(message.account_id);
  if (!work) return false;
  let unread = false;
  for (const action of [...work.running, ...work.pending]) {
    if (action.kind === "markAll" && action.folderIds.includes(message.folder_id)) unread = false;
    if (action.kind === "seen" && action.message.id === message.id) unread = !action.seen;
  }
  return unread;
}

export function projectRows(messages: MessageSummary[], actionsByAccount: ReadonlyMap<number, Action[]>, undo?: QueueState["undo"]) {
  return messages.flatMap((message) => {
    if (undo?.has(message.id)) return [];
    let seen = message.is_seen;
    for (const action of actionsByAccount.get(message.account_id) ?? []) {
      if (action.kind === "markAll") {
        if (action.folderIds.includes(message.folder_id)) seen = true;
      } else if (action.message.id === message.id) {
        if (action.kind === "delete") return [];
        seen = action.seen;
      }
    }
    return [message.is_seen === seen ? message : { ...message, is_seen: seen }];
  });
}

function queuedActions(state: QueueState) {
  return new Map(Array.from(state.accounts, ([id, work]) => [id, [...work.running, ...work.pending]]));
}

export function projectMessages(messages: MessageSummary[], state: QueueState) {
  return projectRows(messages, queuedActions(state), state.undo);
}

export function markAllPending(state: QueueState, accountId: number | null, folderId: number | null) {
  for (const [id, actions] of queuedActions(state)) {
    if (accountId !== null && accountId !== id) continue;
    if (actions.some((action) => action.kind === "markAll" &&
      (folderId === null ? action.folderId === null : action.folderIds.includes(folderId)))) return true;
  }
  return false;
}

export function projectAccounts(accounts: Account[], state: QueueState) {
  const actionsByAccount = queuedActions(state);
  return accounts.map((account) => {
    const actions = [...(actionsByAccount.get(account.id) ?? [])];
    for (const { message } of state.undo.values()) {
      if (message.account_id === account.id) actions.push({ kind: "delete", message });
    }
    if (!actions.length) return account;
    const affected = new Set(actions.flatMap(folderIds));
    const folders = account.folders.map((folder) => {
      if (!affected.has(folder.id)) return folder;
      const projected = applyCountActions(folder.id, state.countBases.get(folder.id) ?? {
        count: folder.unread_count, allSeen: false, seen: new Map(),
      }, actions);
      const unread_count = projected.count;
      return unread_count === folder.unread_count ? folder : { ...folder, unread_count };
    });
    return { ...account, folders };
  });
}

export function applyCountActions(folderId: number, base: CountBase, actions: Action[]) {
  let count = base.count;
  let allSeen = base.allSeen;
  const seen = new Map(base.seen);
  for (const action of actions) {
    if (action.kind === "markAll") {
      if (!action.folderIds.includes(folderId)) continue;
      count = 0;
      allSeen = true;
      seen.clear();
    } else {
      const { message } = action;
      if (message.folder_id !== folderId) continue;
      const previous = seen.get(message.id) ?? (allSeen ? true : message.is_seen);
      const nextSeen = action.kind === "delete" || action.seen;
      if (previous !== undefined) count += Number(previous) - Number(nextSeen);
      seen.set(message.id, nextSeen);
    }
  }
  return { count: Math.max(0, count), allSeen, seen };
}

export function selectVisibleMessages(
  pages: { items: MessageSummary[] }[],
  unfilteredPages: { items: MessageSummary[] }[],
  folderIds: ReadonlySet<number>,
  unreadOnly: boolean,
  state: QueueState,
) {
  const byId = new Map<number, MessageSummary>();
  for (const { items } of pages) {
    for (const message of items) {
      if (folderIds.has(message.folder_id) && !byId.has(message.id)) byId.set(message.id, message);
    }
  }
  const initialSize = byId.size;
  for (const { items } of unfilteredPages) {
    for (const message of items) {
      if (folderIds.has(message.folder_id) && !byId.has(message.id) && hasUnreadIntent(message, state)) {
        byId.set(message.id, message);
      }
    }
  }
  const visible = projectMessages(Array.from(byId.values()), state)
    .filter((message) => !unreadOnly || !message.is_seen);
  if (byId.size !== initialSize) visible.sort((a, b) =>
    (b.date_sent ?? "").localeCompare(a.date_sent ?? "") || b.id - a.id);
  return visible;
}
