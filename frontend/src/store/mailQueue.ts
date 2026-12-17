import { useEffect } from "react";
import { useQueryClient, type InfiniteData, type QueryClient } from "@tanstack/react-query";
import { create } from "zustand";
import { api } from "../api/client";
import { sessionSignal } from "../api/session";
import { affectsMailQuery, type MailEvent } from "../api/mailEvents";
import type { Account, MessageListPage, MessageSummary } from "../api/types";
import { toast, useToastStore } from "./toastStore";

type MessageIdentity = Pick<MessageSummary, "id" | "account_id" | "folder_id"> &
  Partial<Pick<MessageSummary, "is_seen">>;

interface MarkAllTarget {
  accountId: number;
  folderId: number | null;
  folderIds: number[];
}

type MessageAction = { message: MessageIdentity } & (
  { kind: "seen"; seen: boolean } | { kind: "delete" }
);
type MarkAllAction = MarkAllTarget & { kind: "markAll"; mailboxRevision?: number };
type Action = MessageAction | MarkAllAction;

interface AccountWork {
  running: Action[];
  pending: Action[];
}

interface UndoDelete {
  message: MessageIdentity;
  timer: number;
  toastId: number;
}

interface QueueState {
  accounts: ReadonlyMap<number, AccountWork>;
  undo: ReadonlyMap<number, UndoDelete>;
}

interface BatchResult {
  succeeded: number[];
  failed: { id: number; error: string }[];
}

export const useMailQueue = create<QueueState>(() => ({
  accounts: new Map(),
  undo: new Map(),
}));

const UNDO_WINDOW_MS = 5000;
const DELETE_COMMIT_MS = 5300;
const BATCH_LIMIT = 500;
const readVersions = new Map<number, number>();
const requests = new Map<number, AbortController>();
let cache: QueryClient | undefined;
let drainScheduled = false;
let refreshListener: ((event: MailEvent) => void) | undefined;

export function subscribeToMailQueueRefresh(listener: (event: MailEvent) => void) {
  refreshListener = listener;
  return () => {
    if (refreshListener === listener) refreshListener = undefined;
  };
}

// Keep the starting counts and seen values while local work is projected.
// Live sync may publish a server count before its mutation reply arrives.
const countBases = new Map<number, { count: number; allSeen: boolean; seen: Map<number, boolean> }>();

function rememberCount(accountId: number, folderId: number) {
  if (countBases.has(folderId)) return;
  const folder = cache?.getQueryData<Account[]>(["accounts"])
    ?.find((account) => account.id === accountId)?.folders.find((item) => item.id === folderId);
  if (folder) countBases.set(folderId, { count: folder.unread_count, allSeen: false, seen: new Map() });
}

function rememberMessage(message: MessageIdentity) {
  rememberCount(message.account_id, message.folder_id);
  const base = countBases.get(message.folder_id);
  if (!base || base.allSeen || base.seen.has(message.id)) return;
  const seen = knownSeen(message.id) ?? message.is_seen;
  if (seen !== undefined) base.seen.set(message.id, seen);
}

function knownSeen(id: number) {
  const lists = cache?.getQueriesData<MessageListPage | InfiniteData<MessageListPage>>({
    predicate: (query) => isMailList(query.queryKey),
  }) ?? [];
  for (const [, data] of lists) {
    if (!data) continue;
    const pages = "pages" in data ? data.pages : [data];
    for (const page of pages) {
      const row = page.items.find((message) => message.id === id);
      if (row) return row.is_seen;
    }
  }
}

function folderIds(action: Action) {
  return action.kind === "markAll" ? action.folderIds : [action.message.folder_id];
}

function releaseCounts(ids: Iterable<number>) {
  const { accounts, undo } = useMailQueue.getState();
  const active = new Set([...accounts.values()].flatMap((work) =>
    [...work.running, ...work.pending].flatMap(folderIds)));
  for (const { message } of undo.values()) active.add(message.folder_id);
  for (const id of ids) {
    if (!active.has(id)) countBases.delete(id);
  }
}

export function readIntentVersion(messageId: number): number {
  return readVersions.get(messageId) ?? 0;
}

export function enqueueSeen(message: MessageIdentity, seen: boolean, expectedVersion?: number) {
  const version = readIntentVersion(message.id);
  if (expectedVersion !== undefined && expectedVersion !== version) return;
  if (isDeleting(message, useMailQueue.getState())) return;
  readVersions.set(message.id, version + 1);
  enqueue(message.account_id, { kind: "seen", message, seen });
}

export function enqueueDelete(message: MessageIdentity) {
  if (isDeleting(message, useMailQueue.getState())) return;
  rememberMessage(message);
  const toastId = toast("Message deleted", {
    actionLabel: "Undo",
    onAction: () => {
      takeUndo(message.id);
      releaseCounts([message.folder_id]);
    },
    duration: UNDO_WINDOW_MS,
  });
  const timer = window.setTimeout(() => takeUndo(message.id, true), DELETE_COMMIT_MS);
  useMailQueue.setState(({ undo }) => ({
    undo: new Map(undo).set(message.id, { message, timer, toastId }),
  }));
}

function takeUndo(id: number, commit = false) {
  const undo = new Map(useMailQueue.getState().undo);
  const reservation = undo.get(id);
  if (!reservation) return;
  window.clearTimeout(reservation.timer);
  useToastStore.getState().dismiss(reservation.toastId);
  undo.delete(id);
  if (commit) {
    const { message } = reservation;
    enqueue(message.account_id, { kind: "delete", message }, undo);
  } else {
    useMailQueue.setState({ undo });
  }
}

function isDeleting(message: MessageIdentity, state: QueueState) {
  const work = state.accounts.get(message.account_id);
  return state.undo.has(message.id) || [work?.running, work?.pending].some((actions) =>
    actions?.some((action) => action.kind === "delete" && action.message.id === message.id));
}

export function enqueueMarkAll(targets: MarkAllTarget[]) {
  const accounts = cache?.getQueryData<Account[]>(["accounts"]);
  for (const target of targets) {
    const mailboxRevision = accounts?.find((account) => account.id === target.accountId)?.mailbox_revision;
    enqueue(target.accountId, { ...target, kind: "markAll", mailboxRevision });
  }
}

function enqueue(accountId: number, action: Action, undo?: QueueState["undo"]) {
  if (action.kind === "markAll") {
    for (const id of action.folderIds) rememberCount(accountId, id);
  } else {
    rememberMessage(action.message);
  }
  const work = useMailQueue.getState().accounts.get(accountId) ?? { running: [], pending: [] };
  const pending = [...work.pending];
  if (action.kind !== "markAll") {
    // A folder-wide read is an ordering boundary for explicit message intents.
    for (let index = pending.length - 1; index >= 0; index--) {
      const previous = pending[index];
      if (previous.kind === "markAll") break;
      if (previous.message.id === action.message.id) {
        pending.splice(index, 1);
        break;
      }
    }
  }
  pending.push(action);
  setWork(accountId, { ...work, pending }, undo);
  scheduleDrain();
}

function setWork(accountId: number, work: AccountWork, undo?: QueueState["undo"]) {
  const accounts = new Map(useMailQueue.getState().accounts);
  if (work.running.length || work.pending.length) accounts.set(accountId, work);
  else accounts.delete(accountId);
  useMailQueue.setState(undo ? { accounts, undo } : { accounts });
}

function scheduleDrain() {
  if (drainScheduled) return;
  drainScheduled = true;
  queueMicrotask(() => {
    drainScheduled = false;
    if (!cache) return;
    for (const [accountId, work] of useMailQueue.getState().accounts) {
      if (!work.running.length && work.pending.length) void drain(cache, accountId, work);
    }
  });
}

async function drain(queryClient: QueryClient, accountId: number, work: AccountWork) {
  const barrier = work.pending.findIndex((action) => action.kind === "markAll");
  const size = barrier === 0 ? 1 : Math.min(BATCH_LIMIT, barrier < 0 ? work.pending.length : barrier);
  const running = work.pending.slice(0, size);
  const controller = new AbortController();
  requests.set(accountId, controller);
  setWork(accountId, { running, pending: work.pending.slice(size) });
  const successful: Action[] = [];
  let error: string | undefined;
  try {
    const first = running[0];
    if (first.kind === "markAll") {
      const params = new URLSearchParams({ account_id: String(accountId) });
      if (first.folderId !== null) params.set("folder_id", String(first.folderId));
      if (first.mailboxRevision !== undefined) params.set("mailbox_revision", String(first.mailboxRevision));
      const result = await api.post<{ failed_folders?: number[] }>(
        `/api/messages/mark-all-read?${params}`, undefined, { signal: controller.signal },
      );
      const failed = result.failed_folders ?? [];
      successful.push({ ...first, folderIds: first.folderIds.filter((id) => !failed.includes(id)) });
      if (failed.length) error = `Could not mark all messages as read in ${failed.length} folder(s).`;
    } else {
      const actions = (running as MessageAction[]).map((action) => action.kind === "delete" ?
        { id: action.message.id, delete: true } : { id: action.message.id, seen: action.seen });
      const result = await api.post<BatchResult>("/api/messages/batch", { account_id: accountId, actions }, {
        signal: controller.signal,
        activity: { label: "Updating messages…", kind: "flags", account_id: accountId },
      });
      const succeeded = new Set(result.succeeded);
      successful.push(...running.filter((action) => action.kind !== "markAll" && succeeded.has(action.message.id)));
      if (succeeded.size < running.length) {
        error = result.failed[0]?.error ?? "Could not update messages.";
        if (running.length > 1) error = `Could not update ${running.length - succeeded.size} message(s). ${error}`;
      }
    }
  } catch (reason) {
    error = reason instanceof Error ? reason.message : "Could not update messages.";
  }
  if (controller.signal.aborted) return;

  const affected = new Set(running.flatMap(folderIds));
  const mailQuery = (key: readonly unknown[]) => mailQueryAffected(key, accountId, affected, queryClient);
  const markedUnread = new Set(successful.flatMap((action) =>
    action.kind === "seen" && !action.seen ? [action.message.folder_id] : []));
  const changes = Array.from(affected, (folder_id): MailEvent => ({
    type: "folder", account_id: accountId, folder_id,
    flags_only: true, removed_only: !markedUnread.has(folder_id),
  }));
  const accounts = queryClient.getQueryData<Account[]>(["accounts"]) ?? [];
  const refresh = (key: readonly unknown[]) => key[0] === "accounts" ||
    changes.some((event) => affectsMailQuery(key, event, accounts));
  await queryClient.cancelQueries({ predicate: (query) => refresh(query.queryKey) });
  if (controller.signal.aborted) return;

  // Commit fetched row and count changes before removing the optimistic layer.
  reconcile(queryClient, successful, mailQuery);
  if (error) toast(error);
  requests.delete(accountId);
  const current = useMailQueue.getState().accounts.get(accountId);
  if (current) setWork(accountId, { ...current, running: [] });
  releaseCounts(affected);
  if (refreshListener) {
    for (const change of changes.length ? changes : [{ type: "counts" }]) refreshListener(change);
  } else {
    void queryClient.invalidateQueries({ predicate: (query) => refresh(query.queryKey) });
  }
  scheduleDrain();
}

function isMailList(key: readonly unknown[]) {
  return key[0] === "mailbox-pages" || (key[0] === "messages" && key[1] !== "detail");
}

function mailQueryAffected(key: readonly unknown[], accountId: number, folders: Set<number>, queryClient: QueryClient) {
  const accounts = queryClient.getQueryData<Account[]>(["accounts"]) ?? [];
  return [...folders].some((folder_id) =>
    affectsMailQuery(key, { type: "folder", account_id: accountId, folder_id }, accounts));
}

export function hasUnreadIntent(message: MessageIdentity, state: QueueState) {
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

function projectRows(messages: MessageSummary[], actionsByAccount: ReadonlyMap<number, Action[]>, undo?: QueueState["undo"]) {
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
      const projected = applyCountActions(folder.id, countBases.get(folder.id) ?? {
        count: folder.unread_count, allSeen: false, seen: new Map(),
      }, actions);
      const unread_count = projected.count;
      return unread_count === folder.unread_count ? folder : { ...folder, unread_count };
    });
    return { ...account, folders };
  });
}

function applyCountActions(folderId: number, base: NonNullable<ReturnType<typeof countBases.get>>, actions: Action[]) {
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

function reconcile(queryClient: QueryClient, actions: Action[], affects: (key: readonly unknown[]) => boolean) {
  if (!actions.length) return;
  const accountId = actions[0].kind === "markAll" ? actions[0].accountId : actions[0].message.account_id;
  const byAccount = new Map([[accountId, actions]]);
  const patchPage = (page: MessageListPage, recentUnread: boolean): MessageListPage => {
    const rows = projectRows(page.items, byAccount);
    return { ...page, items: recentUnread ? rows.filter((row) => !row.is_seen) : rows };
  };
  const queries = queryClient.getQueriesData<MessageListPage | InfiniteData<MessageListPage>>({
    predicate: (query) => isMailList(query.queryKey) && affects(query.queryKey),
  });
  for (const [key, data] of queries) {
    if (!data) continue;
    const patch = (page: MessageListPage) => patchPage(page, key[1] === "recent-unread");
    queryClient.setQueryData(key, "pages" in data ? { ...data, pages: data.pages.map(patch) } : patch(data));
  }

  const affected = new Set(actions.flatMap(folderIds));
  for (const id of affected) {
    const base = countBases.get(id);
    if (base) countBases.set(id, applyCountActions(id, base, actions));
  }
  queryClient.setQueryData<Account[]>(["accounts"], (accounts) => accounts?.map((account) => {
    if (account.id !== accountId) return account;
    const folders = account.folders.map((folder) => {
      const count = countBases.get(folder.id)?.count;
      return affected.has(folder.id) && count !== undefined ? { ...folder, unread_count: count } : folder;
    });
    return { ...account, folders };
  }));
}

export function cancelMailboxQueue(accountId: number) {
  requests.get(accountId)?.abort();
  requests.delete(accountId);
  const state = useMailQueue.getState();
  const work = state.accounts.get(accountId);
  const affected = new Set(work ? [...work.running, ...work.pending].flatMap(folderIds) : []);
  for (const [id, { message }] of state.undo) {
    if (message.account_id === accountId) {
      takeUndo(id);
      affected.add(message.folder_id);
    }
  }
  setWork(accountId, { running: [], pending: [] });
  releaseCounts(affected);
}

export function useMailQueueSession(authenticated: boolean, loading: boolean) {
  const queryClient = useQueryClient();
  useEffect(() => {
    if (loading) return;
    const clearQueue = () => {
      cache = undefined;
      for (const request of requests.values()) request.abort();
      requests.clear();
      for (const id of useMailQueue.getState().undo.keys()) takeUndo(id);
      readVersions.clear();
      countBases.clear();
      useMailQueue.setState({ accounts: new Map() });
    };
    if (!authenticated) {
      clearQueue();
      return;
    }
    sessionSignal.addEventListener("abort", clearQueue, { once: true });
    cache = queryClient;
    scheduleDrain();
    const onBeforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    let listening = false;
    const syncWarning = ({ accounts, undo }: QueueState) => {
      const busy = accounts.size > 0 || undo.size > 0;
      if (busy === listening) return;
      listening = busy;
      if (busy) window.addEventListener("beforeunload", onBeforeUnload);
      else window.removeEventListener("beforeunload", onBeforeUnload);
    };
    syncWarning(useMailQueue.getState());
    const unsubscribe = useMailQueue.subscribe(syncWarning);
    return () => {
      unsubscribe();
      sessionSignal.removeEventListener("abort", clearQueue);
      window.removeEventListener("beforeunload", onBeforeUnload);
    };
  }, [authenticated, loading, queryClient]);
}
