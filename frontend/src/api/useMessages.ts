import { useInfiniteQuery, useMutation, useQuery, useQueryClient, type InfiniteData, type QueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";

import { api, ApiError } from "./client";
import type { MessageDetail, MessageListPage, MessageSummary } from "./types";
import { useAccounts } from "./useAccounts";
import { enqueueSeen, readIntentVersion } from "../store/mailQueue";

export interface SendResult {
  sent: boolean;
  warning: string | null;
  rejected_recipients: string[];
}

interface MessageFilters {
  accountId?: number | null;
  folderId?: number | null;
  unreadOnly?: boolean;
  search?: string;
  allFolders?: boolean;
}

function lastPage(pages: MessageListPage[] | undefined) {
  return pages?.[pages.length - 1];
}

function buildQuery(filters: MessageFilters, cursor?: string | null) {
  const params = new URLSearchParams();
  if (filters.accountId) params.set("account_id", String(filters.accountId));
  if (filters.folderId) params.set("folder_id", String(filters.folderId));
  if (filters.unreadOnly) params.set("unread_only", "true");
  if (filters.search) params.set("search", filters.search);
  if (cursor) params.set("cursor", cursor);
  return params.toString();
}

export function useMessages(filters: MessageFilters) {
  const cache = useQueryClient();
  const accounts = useAccounts();
  const membership = (accounts.data ?? []).filter((account) => account.is_active &&
    (filters.accountId == null || account.id === filters.accountId)).flatMap((account) =>
    account.folders.filter((folder) => filters.allFolders ||
      (filters.folderId != null ? folder.id === filters.folderId : folder.is_inbox))
      .map((folder) => folder.id)).join(",");
  const local = useInfiniteQuery({
    queryKey: ["messages", filters],
    queryFn: ({ pageParam, signal }) =>
      api.get<MessageListPage>(`/api/messages?${buildQuery(filters, pageParam)}`, {
        signal, activity: { label: pageParam ? "Loading more messages…" :
          cache.getQueryData(["messages", filters]) ? "Refreshing messages…" : "Loading messages…",
          kind: "list", priority: 25, account_id: filters.accountId, folder_id: filters.folderId },
      }),
    initialPageParam: null as string | null,
    getNextPageParam: (lastPage) => lastPage.next_cursor,
  });
  const startKey = ["mailbox-query", filters, membership];
  const scope = JSON.stringify(startKey);
  const lastReadyJob = useRef<{ id: string; scope: string } | null>(null);
  const start = useQuery({
    queryKey: startKey,
    queryFn: ({ signal }) => api.post<{ id: string }>("/api/mailbox-queries", {
      account_id: filters.accountId, folder_id: filters.folderId,
      unread_only: filters.unreadOnly ?? false, search: filters.search ?? "",
      all_folders: filters.allFolders ?? false,
    }, { signal, activity: false }),
    enabled: membership !== "",
    staleTime: 30_000,
  });
  const remote = useInfiniteQuery({
    queryKey: ["mailbox-pages", filters, start.data?.id],
    queryFn: ({ pageParam, signal }) => api.get<MessageListPage>(
      `/api/mailbox-queries/${start.data!.id}?page=${pageParam}`, { signal,
        activity: pageParam === "0" ? false : { label: "Loading more messages…", kind: "list",
          priority: 25, account_id: filters.accountId, folder_id: filters.folderId } }),
    enabled: start.data !== undefined && membership !== "",
    initialPageParam: "0",
    getNextPageParam: (page) => page.next_cursor,
    refetchInterval: (query) => lastPage(query.state.data?.pages)?.query_status === "pending" ? 750 : false,
    staleTime: 30_000,
    retry: false,
  });
  const id = start.data?.id;
  useEffect(() => {
    if (remote.error instanceof ApiError && remote.error.status === 410) {
      void cache.invalidateQueries({ queryKey: startKey, exact: true });
    }
  }, [cache, remote.error]);
  useEffect(() => {
    if (!id) return;
    return () => {
      // StrictMode's effect replay must not cancel a query still being observed.
      window.setTimeout(() => {
        const current = cache.getQueryCache().find({ queryKey: startKey, exact: true });
        const replaced = cache.getQueryData<{ id: string }>(startKey)?.id !== id;
        const data = cache.getQueryData<{ pages: MessageListPage[] }>(["mailbox-pages", filters, id]);
        if (replaced || (!current?.getObserversCount() && lastPage(data?.pages)?.query_status === "pending")) {
          void api.delete(`/api/mailbox-queries/${id}`).catch(() => {});
          if (!current?.getObserversCount()) cache.removeQueries({ queryKey: startKey, exact: true });
        }
      }, 0);
    };
    // The serialized scope, rather than a newly allocated filters object, owns the job.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cache, id, scope]);
  const ready = remote.data?.pages[0]?.query_status !== "pending" && remote.data !== undefined;
  const last = lastPage(remote.data?.pages);
  const allFailed = Boolean(last?.folders_total && last.errors?.length === last.folders_total);
  useEffect(() => {
    if (id && ready && !allFailed) lastReadyJob.current = { id, scope };
  }, [id, scope, ready, allFailed]);
  const previous = lastReadyJob.current;
  const previousData = !ready && !remote.isError && !start.isError && previous?.scope === scope ?
    cache.getQueryData<InfiniteData<MessageListPage>>(["mailbox-pages", filters, previous.id]) : undefined;
  const query = ready && !allFailed ? remote : local;
  // Keep cached matches from failed folders when the other providers succeed.
  const failedFolders = new Set(last?.errors?.map((error) => error.folder_id));
  const remoteIds = new Set(remote.data?.pages.flatMap((page) => page.items.map((item) => item.id)));
  const cached = ready && !allFailed && failedFolders.size ?
    local.data?.pages.flatMap((page) => page.items).filter((item) =>
      failedFolders.has(item.folder_id) && !remoteIds.has(item.id)) ?? [] : [];
  const data = cached.length && remote.data ? { ...remote.data, pages: [
    { ...remote.data.pages[0], items: [...remote.data.pages[0].items, ...cached].sort((a, b) =>
      (b.date_sent ?? "").localeCompare(a.date_sent ?? "") || b.id - a.id) }, ...remote.data.pages.slice(1),
  ] } : previousData ?? query.data;
  const checking = membership !== "" && !start.isError && !remote.isError &&
    (start.isPending || remote.isPending || last?.query_status === "pending");
  const warning = start.isError || remote.isError ?
    "Could not check the mail server. Showing cached messages; refresh to retry." :
    last?.errors?.length ? `Results are incomplete: ${last.errors.map((error) => error.name).join(", ")} could not be checked. Cached messages are shown where available.` : null;
  return { ...query, data, hasNextPage: !previousData && query.hasNextPage, checking, warning,
    progress: last?.folders_total ? `${last.folders_checked ?? 0}/${last.folders_total} folders` : null,
  };
}

// Observe inbox folders across accounts, excluding historical backfills. A membership
// change uses a fresh query so notification tracking can establish a new baseline.
export function useRecentUnread(membership: string) {
  return useQuery({
    queryKey: ["messages", "recent-unread", membership],
    queryFn: () => api.get<MessageListPage>("/api/messages?unread_only=true&notifications_only=true&limit=200"),
  });
}

export function cachedMessageSummary(cache: QueryClient, id: number): MessageSummary | undefined {
  const queries = cache.getQueryCache().findAll({ predicate: (query) =>
    query.queryKey[0] === "mailbox-pages" ||
    (query.queryKey[0] === "messages" && typeof query.queryKey[1] === "object"),
  }).sort((a, b) => b.state.dataUpdatedAt - a.state.dataUpdatedAt);
  for (const query of queries) {
    const data = query.state.data as InfiniteData<MessageListPage> | undefined;
    for (const page of data?.pages ?? []) {
      const message = page.items.find((item) => item.id === id);
      if (message) return message;
    }
  }
}

export function useMessage(id: number | null) {
  const queryClient = useQueryClient();
  const opening = useRef<{ id: number; version: number; recorded: boolean } | null>(null);
  const query = useQuery({
    queryKey: ["messages", "detail", id],
    queryFn: ({ signal }) => api.get<MessageDetail>(`/api/messages/${id}?mark_seen=false`, { signal, activity: {
      label: queryClient.getQueryData(["messages", "detail", id]) ? "Refreshing message…" : "Opening message…",
      kind: "message", message_id: id,
    } }),
    enabled: id !== null,
    staleTime: Infinity,
  });
  useEffect(() => {
    if (id === null) {
      opening.current = null;
      return;
    }
    if (opening.current?.id !== id) {
      opening.current = { id, version: readIntentVersion(id), recorded: false };
    }
    if (query.isSuccess && query.data.id === id && !opening.current.recorded) {
      opening.current.recorded = true;
      enqueueSeen(cachedMessageSummary(queryClient, id) ?? query.data, true, opening.current.version);
    }
  }, [id, query.isSuccess, query.data, queryClient]);
  return query;
}

export function useReply() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({
      id,
      accountId,
      mailboxRevision,
      to,
      cc,
      bcc,
      subject,
      bodyHtml,
    }: {
      id: number;
      accountId?: number;
      mailboxRevision?: number;
      to: string[];
      cc?: string[];
      bcc?: string[];
      subject: string;
      bodyHtml: string;
    }) =>
      api.post<SendResult>(`/api/messages/${id}/reply`, {
        account_id: accountId,
        mailbox_revision: mailboxRevision,
        to,
        cc: cc ?? [],
        bcc: bcc ?? [],
        subject,
        body_html: bodyHtml,
      }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["messages"] }),
  });
}

export function useForward() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({
      id,
      accountId,
      mailboxRevision,
      to,
      cc,
      bcc,
      subject,
      bodyHtml,
    }: {
      id: number;
      accountId?: number;
      mailboxRevision?: number;
      to: string[];
      cc?: string[];
      bcc?: string[];
      subject: string;
      bodyHtml: string;
    }) =>
      api.post<SendResult>(`/api/messages/${id}/forward`, {
        account_id: accountId,
        mailbox_revision: mailboxRevision,
        to,
        cc: cc ?? [],
        bcc: bcc ?? [],
        subject,
        body_html: bodyHtml,
      }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["messages"] }),
  });
}
