import { useEffect } from "react";
import { useQueryClient, type InfiniteData, type QueryClient } from "@tanstack/react-query";
import { create } from "zustand";
import { api } from "../api/client";
import { sessionSignal } from "../api/session";
import { affectsMailQuery, type MailEvent } from "../api/mailEvents";
import type { Account, MessageListPage } from "../api/types";
import { reconcileMailCache } from "../api/mailCache";
import { isMailList, mailKeys } from "../api/mailKeys";
import { folderIds, isDeleting, type AccountWork, type Action, type MarkAllTarget, type MessageAction,
  type MessageIdentity, type QueueState } from "./mailProjection";
import { toast, useToastStore } from "./toastStore";

interface BatchResult {
  succeeded: number[];
  failed: { id: number; error: string }[];
}

export const useMailQueue = create<QueueState>(() => ({
  accounts: new Map(),
  countBases: new Map(),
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
function rememberCount(accountId: number, folderId: number) {
  const { countBases } = useMailQueue.getState();
  if (countBases.has(folderId)) return;
  const folder = cache?.getQueryData<Account[]>(mailKeys.accounts)
    ?.find((account) => account.id === accountId)?.folders.find((item) => item.id === folderId);
  if (folder) useMailQueue.setState({
    countBases: new Map(countBases).set(folderId, { count: folder.unread_count, allSeen: false, seen: new Map() }),
  });
}

function rememberMessage(message: MessageIdentity) {
  rememberCount(message.account_id, message.folder_id);
  const { countBases } = useMailQueue.getState();
  const base = countBases.get(message.folder_id);
  if (!base || base.allSeen || base.seen.has(message.id)) return;
  const seen = knownSeen(message.id) ?? message.is_seen;
  if (seen !== undefined) useMailQueue.setState({
    countBases: new Map(countBases).set(message.folder_id, {
      ...base, seen: new Map(base.seen).set(message.id, seen),
    }),
  });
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

function releaseCounts(ids: Iterable<number>) {
  const { accounts, undo, countBases } = useMailQueue.getState();
  const next = new Map(countBases);
  const active = new Set([...accounts.values()].flatMap((work) =>
    [...work.running, ...work.pending].flatMap(folderIds)));
  for (const { message } of undo.values()) active.add(message.folder_id);
  for (const id of ids) {
    if (!active.has(id)) next.delete(id);
  }
  if (next.size !== countBases.size) useMailQueue.setState({ countBases: next });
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

export function enqueueMarkAll(targets: MarkAllTarget[]) {
  const accounts = cache?.getQueryData<Account[]>(mailKeys.accounts);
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

function setWork(accountId: number, work: AccountWork, undo?: QueueState["undo"],
  countBases = useMailQueue.getState().countBases) {
  const accounts = new Map(useMailQueue.getState().accounts);
  if (work.running.length || work.pending.length) accounts.set(accountId, work);
  else accounts.delete(accountId);
  useMailQueue.setState(undo ? { accounts, undo, countBases } : { accounts, countBases });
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
  const markedUnread = new Set(successful.flatMap((action) =>
    action.kind === "seen" && !action.seen ? [action.message.folder_id] : []));
  const changes = Array.from(affected, (folder_id): MailEvent => ({
    type: "folder", account_id: accountId, folder_id,
    flags_only: true, removed_only: !markedUnread.has(folder_id),
  }));
  const accounts = queryClient.getQueryData<Account[]>(mailKeys.accounts) ?? [];
  const refresh = (key: readonly unknown[]) => key[0] === mailKeys.accounts[0] ||
    changes.some((event) => affectsMailQuery(key, event, accounts));
  await queryClient.cancelQueries({ predicate: (query) => refresh(query.queryKey) });
  if (controller.signal.aborted) return;

  // Commit fetched row and count changes before removing the optimistic layer.
  const countBases = reconcileMailCache(queryClient, successful, useMailQueue.getState().countBases);
  if (error) toast(error);
  requests.delete(accountId);
  const current = useMailQueue.getState().accounts.get(accountId);
  if (current) setWork(accountId, { ...current, running: [] }, undefined, countBases);
  releaseCounts(affected);
  if (refreshListener) {
    for (const change of changes.length ? changes : [{ type: "counts" }]) refreshListener(change);
  } else {
    void queryClient.invalidateQueries({ predicate: (query) => refresh(query.queryKey) });
  }
  scheduleDrain();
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
      useMailQueue.setState({ accounts: new Map(), countBases: new Map() });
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
