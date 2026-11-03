import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";

import { api, ApiError } from "./client";
import type { MessageDetail, MessageListPage } from "./types";
import { useAccounts } from "./useAccounts";
import { toast } from "../store/toastStore";

interface SendResult {
  sent: boolean;
  warning: string | null;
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
  }, [cache, id, JSON.stringify(startKey)]);
  const ready = remote.data?.pages[0]?.query_status !== "pending" && remote.data !== undefined;
  const last = lastPage(remote.data?.pages);
  const allFailed = Boolean(last?.folders_total && last.errors?.length === last.folders_total);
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
  ] } : query.data;
  const checking = membership !== "" && !start.isError && !remote.isError &&
    (start.isPending || remote.isPending || last?.query_status === "pending");
  const warning = start.isError || remote.isError ?
    "Could not check the mail server. Showing cached messages; refresh to retry." :
    last?.errors?.length ? `Results are incomplete: ${last.errors.map((error) => error.name).join(", ")} could not be checked. Cached messages are shown where available.` : null;
  return { ...query, data, checking, warning,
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

export function useMessage(id: number | null) {
  const queryClient = useQueryClient();
  const lastOpened = useRef<number | null>(null);
  const query = useQuery({
    queryKey: ["messages", "detail", id],
    queryFn: async ({ signal }) => {
      const detail = await api.get<MessageDetail>(`/api/messages/${id}`, { signal, activity: {
        label: queryClient.getQueryData(["messages", "detail", id]) ? "Refreshing message…" : "Opening message…",
        kind: "message", message_id: id,
      } });
      // Opening a message marks it read server-side (if it wasn't already), which
      // changes unread counts, so refresh the list and sidebar caches.
      queryClient.invalidateQueries({ queryKey: ["accounts"] });
      queryClient.invalidateQueries({ queryKey: ["messages"], exact: false, predicate: (query) =>
        query.queryKey[1] !== "detail"
      });
      queryClient.invalidateQueries({ queryKey: ["mailbox-pages"] });
      return detail;
    },
    enabled: id !== null,
    staleTime: Infinity,
  });
  useEffect(() => {
    if (lastOpened.current === id) return;
    lastOpened.current = id;
    // Reopening a cached body still marks the message read, through a small flag
    // operation rather than downloading the immutable body again.
    if (id === null || !query.data || query.isFetching) return;
    void api.post(`/api/messages/${id}/flags`, { seen: true }).then(() => {
      void queryClient.invalidateQueries({ queryKey: ["accounts"] });
      void queryClient.invalidateQueries({ queryKey: ["mailbox-pages"] });
      void queryClient.invalidateQueries({ queryKey: ["messages"], predicate: (item) => item.queryKey[1] !== "detail" });
    }).catch(() => toast("Could not mark the message as read. Try again."));
  }, [id, queryClient]);
  return query;
}

export function useUpdateFlags() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ id, seen, flagged }: { id: number; seen?: boolean; flagged?: boolean }) =>
      api.post(`/api/messages/${id}/flags`, { seen, flagged }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["messages"], predicate: (query) => query.queryKey[1] !== "detail" });
      queryClient.invalidateQueries({ queryKey: ["mailbox-pages"] });
      queryClient.invalidateQueries({ queryKey: ["mailbox-query"], predicate: (query) =>
        Boolean((query.queryKey[1] as MessageFilters)?.unreadOnly) });
      queryClient.invalidateQueries({ queryKey: ["accounts"] });
    },
  });
}

export function useMarkAllRead() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ accountId, folderId }: { accountId?: number | null; folderId?: number | null }) => {
      const params = new URLSearchParams();
      if (accountId) params.set("account_id", String(accountId));
      if (folderId) params.set("folder_id", String(folderId));
      const qs = params.toString();
      return api.post(`/api/messages/mark-all-read${qs ? `?${qs}` : ""}`);
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["messages"], predicate: (query) => query.queryKey[1] !== "detail" });
      queryClient.invalidateQueries({ queryKey: ["mailbox-query"] });
      queryClient.invalidateQueries({ queryKey: ["accounts"] });
    },
  });
}

export function useDeleteMessage() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => api.delete(`/api/messages/${id}`),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["messages"], predicate: (query) => query.queryKey[1] !== "detail" });
      queryClient.invalidateQueries({ queryKey: ["mailbox-query"] });
      queryClient.invalidateQueries({ queryKey: ["accounts"] });
    },
  });
}

export function useReply() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({
      id,
      accountId,
      to,
      cc,
      bcc,
      subject,
      bodyHtml,
    }: {
      id: number;
      accountId?: number;
      to: string[];
      cc?: string[];
      bcc?: string[];
      subject: string;
      bodyHtml: string;
    }) =>
      api.post<SendResult>(`/api/messages/${id}/reply`, {
        account_id: accountId,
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
      to,
      cc,
      bcc,
      subject,
      bodyHtml,
    }: {
      id: number;
      accountId?: number;
      to: string[];
      cc?: string[];
      bcc?: string[];
      subject: string;
      bodyHtml: string;
    }) =>
      api.post<SendResult>(`/api/messages/${id}/forward`, {
        account_id: accountId,
        to,
        cc: cc ?? [],
        bcc: bcc ?? [],
        subject,
        body_html: bodyHtml,
      }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["messages"] }),
  });
}
