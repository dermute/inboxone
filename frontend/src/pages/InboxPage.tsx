import { useQueryClient, type InfiniteData } from "@tanstack/react-query";
import * as Dialog from "@radix-ui/react-dialog";
import { useEffect, useMemo, useState } from "react";

import { useProjectedAccounts } from "../api/useAccounts";
import { api } from "../api/client";
import { cachedMessageSummary, useMessages } from "../api/useMessages";
import type { MessageDetail, MessageListPage, MessageSummary } from "../api/types";
import AccountFilterRail from "../components/AccountFilterRail";
import ComposeModal from "../components/ComposeModal";
import MessageList from "../components/MessageList";
import MessageReadingPane from "../components/MessageReadingPane";
import { enqueueDelete, enqueueMarkAll, enqueueSeen, hasUnreadIntent, markAllPending, projectMessages, useMailQueue } from "../store/mailQueue";
import { toast } from "../store/toastStore";
import { useUiStore } from "../store/uiStore";

export default function InboxPage() {
  const projectedAccounts = useProjectedAccounts();
  const accounts = projectedAccounts ?? [];
  const queue = useMailQueue();
  const cache = useQueryClient();
  const selectedAccountId = useUiStore((s) => s.selectedAccountId);
  const setSelectedAccountId = useUiStore((s) => s.setSelectedAccountId);
  const selectedFolderId = useUiStore((s) => s.selectedFolderId);
  const setSelectedFolderId = useUiStore((s) => s.setSelectedFolderId);
  const selectedMessageId = useUiStore((s) => s.selectedMessageId);
  const setSelectedMessageId = useUiStore((s) => s.setSelectedMessageId);

  function selectAccount(id: number | null) {
    void api.post(`/api/sync/trigger?navigation=true${id === null ? "" : `&account_id=${id}`}`).catch((err) => toast(err instanceof Error ? err.message : "Could not request refresh"));
    setSelectedMessageId(null);
    setSelectedAccountId(id);
    setSelectedFolderId(null);
  }

  function selectFolder(accountId: number, folderId: number | null) {
    const folder = accounts?.find((account) => account.id === accountId)?.folders.find((item) => item.id === folderId);
    void api.post(`/api/sync/trigger?${folderId === null ? `account_id=${accountId}` : `folder_id=${folderId}`}&navigation=true`, undefined,
      { activity: { label: folder ? `Refreshing ${folder.display_name || folder.imap_path}…` : "Refreshing account…",
        kind: "sync", account_id: accountId, folder_id: folderId } }).catch((err) => toast(err instanceof Error ? err.message : "Could not request refresh"));
    setSelectedMessageId(null);
    setSelectedAccountId(accountId);
    setSelectedFolderId(folderId);
  }

  const [searchQuery, setSearchQuery] = useState("");
  const [debouncedSearch, setDebouncedSearch] = useState("");
  const [unreadOnly, setUnreadOnly] = useState(false);
  const [allFolders, setAllFolders] = useState(false);

  useEffect(() => {
    const timer = window.setTimeout(() => setDebouncedSearch(searchQuery.trim()), 250);
    return () => window.clearTimeout(timer);
  }, [searchQuery]);

  const filters = useMemo(() => ({
    accountId: selectedAccountId,
    folderId: selectedFolderId,
    unreadOnly,
    search: debouncedSearch,
    allFolders: allFolders && debouncedSearch.length > 0,
  }), [selectedAccountId, selectedFolderId, unreadOnly, debouncedSearch, allFolders]);
  const messagesQuery = useMessages(filters);
  const [railOpen, setRailOpen] = useState(false);

  const messages = useMemo(() => {
    const byId = new Map<number, MessageSummary>();
    for (const page of messagesQuery.data?.pages ?? []) {
      for (const message of page.items) {
        if (!byId.has(message.id)) byId.set(message.id, message);
      }
    }
    const previousSize = byId.size;
    if (filters.unreadOnly) {
      const unfiltered = { ...filters, unreadOnly: false };
      const snapshots = cache.getQueriesData<InfiniteData<MessageListPage>>({
        queryKey: ["mailbox-pages", unfiltered],
      });
      const local = cache.getQueryData<InfiniteData<MessageListPage>>(["messages", unfiltered]);
      for (const data of [...snapshots.map(([, data]) => data), local]) {
        for (const page of data?.pages ?? []) {
          for (const message of page.items) {
            if (!byId.has(message.id) && hasUnreadIntent(message, queue)) byId.set(message.id, message);
          }
        }
      }
    }
    const projected = projectMessages(Array.from(byId.values()), queue)
      .filter((message) => !filters.unreadOnly || !message.is_seen);
    if (byId.size !== previousSize) projected.sort((a, b) =>
      (b.date_sent ?? "").localeCompare(a.date_sent ?? "") || b.id - a.id);
    return projected;
  }, [cache, filters, messagesQuery.data, queue]);
  const markAllTargets = accounts.flatMap((account) => {
    if (!account.is_active || (selectedAccountId !== null && account.id !== selectedAccountId)) return [];
    const folderIds = account.folders.filter((folder) =>
      selectedFolderId === null ? folder.is_inbox : folder.id === selectedFolderId
    ).map((folder) => folder.id);
    return folderIds.length ? [{ accountId: account.id, folderId: selectedFolderId, folderIds }] : [];
  });
  const targetFolderIds = new Set(markAllTargets.flatMap((target) => target.folderIds));
  useEffect(() => {
    if (selectedFolderId !== null && projectedAccounts && !projectedAccounts.some((account) =>
      account.folders.some((folder) => folder.id === selectedFolderId))) {
      setSelectedFolderId(null);
      setSelectedMessageId(null);
    }
  }, [projectedAccounts, selectedFolderId, setSelectedFolderId, setSelectedMessageId]);

  function handleDelete(messageOrId: MessageDetail | number) {
    const id = typeof messageOrId === "number" ? messageOrId : messageOrId.id;
    const message = cachedMessageSummary(cache, id) ??
      (typeof messageOrId === "number" ? messages.find((item) => item.id === id) : messageOrId);
    if (!message) return;
    enqueueDelete(message);
    if (selectedMessageId === id) setSelectedMessageId(null);
  }

  const rail = (
    <AccountFilterRail
      accounts={accounts}
      selectedAccountId={selectedAccountId}
      selectedFolderId={selectedFolderId}
      onSelect={selectAccount}
      onSelectFolder={selectFolder}
      onNavigate={() => setRailOpen(false)}
    />
  );

  return (
    <div className="flex h-full gap-3 p-3">
      <div className="hidden shrink-0 lg:block lg:h-full">{rail}</div>
      {/* Below lg the rail becomes a drawer; Radix supplies focus trap and Esc. */}
      <Dialog.Root open={railOpen} onOpenChange={setRailOpen}>
        <Dialog.Portal>
          <Dialog.Overlay className="fixed inset-0 z-40 bg-black/30 backdrop-blur-sm lg:hidden" />
          <Dialog.Content
            aria-describedby={undefined}
            className="fixed inset-y-0 left-0 z-40 w-72 p-3 lg:hidden"
          >
            <Dialog.Title className="sr-only">Accounts and folders</Dialog.Title>
            {rail}
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>
      {/* Below lg only one pane is visible: the list, or the message once one is open. */}
      <div
        className={`glass-panel w-full shrink-0 overflow-hidden lg:w-[380px] ${
          selectedMessageId !== null ? "hidden lg:block" : ""
        }`}
      >
        <MessageList
          messages={messages}
          selectedId={selectedMessageId}
          onSelect={setSelectedMessageId}
          onLoadMore={() => messagesQuery.fetchNextPage()}
          hasMore={!!messagesQuery.hasNextPage}
          isLoading={messagesQuery.isLoading}
          checking={messagesQuery.checking}
          progress={messagesQuery.progress}
          warning={messagesQuery.warning}
          allFolders={allFolders}
          onAllFoldersChange={setAllFolders}
          hasUnread={accounts.some((account) => account.folders.some((folder) =>
            targetFolderIds.has(folder.id) && folder.unread_count > 0))}
          searchQuery={searchQuery}
          onSearchQueryChange={(query) => {
            setSearchQuery(query);
            setSelectedMessageId(null);
          }}
          unreadOnly={unreadOnly}
          onUnreadOnlyChange={(enabled) => {
            setUnreadOnly(enabled);
            setSelectedMessageId(null);
          }}
          onMarkRead={(id, seen) => {
            const message = cachedMessageSummary(cache, id) ?? messages.find((item) => item.id === id);
            if (message) enqueueSeen(message, seen);
          }}
          onMarkAllRead={() => enqueueMarkAll(markAllTargets)}
          markAllPending={markAllPending(queue, selectedAccountId, selectedFolderId)}
          onDelete={handleDelete}
          onOpenRail={() => setRailOpen(true)}
        />
      </div>
      <div
        className={`glass-panel flex-1 overflow-hidden ${
          selectedMessageId === null ? "hidden lg:block" : ""
        }`}
      >
        <MessageReadingPane
          key={selectedMessageId}
          messageId={selectedMessageId}
          onDelete={handleDelete}
          onBack={() => setSelectedMessageId(null)}
        />
      </div>
      <ComposeModal />
    </div>
  );
}
