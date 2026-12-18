import { onlineManager, useQueryClient, type InfiniteData } from "@tanstack/react-query";
import * as Dialog from "@radix-ui/react-dialog";
import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore, type CSSProperties } from "react";

import { useProjectedAccounts } from "../api/useAccounts";
import { mailKeys } from "../api/mailKeys";
import { api } from "../api/client";
import { cachedMessageSummary, useMessages } from "../api/useMessages";
import type { MessageDetail, MessageListPage, MessageSummary } from "../api/types";
import AccountFilterRail from "../components/AccountFilterRail";
import PaneResizer from "../components/PaneResizer";
import { paneBounds, useLayoutStore } from "../store/layoutStore";
import MessageList from "../components/MessageList";
import MessageReadingPane from "../components/MessageReadingPane";
import { enqueueDelete, enqueueMarkAll, enqueueSeen, useMailQueue } from "../store/mailQueue";
import { markAllPending, selectVisibleMessages } from "../store/mailProjection";
import { toast } from "../store/toastStore";
import { useUiStore } from "../store/uiStore";

export default function InboxPage() {
  const online = useSyncExternalStore(onlineManager.subscribe, () => onlineManager.isOnline());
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

  const searching = Boolean(searchQuery.trim() || debouncedSearch);
  const filters = useMemo(() => ({
    accountId: selectedAccountId,
    folderId: selectedFolderId,
    unreadOnly,
    search: debouncedSearch,
    allFolders: selectedFolderId === null && allFolders && debouncedSearch.length > 0,
  }), [selectedAccountId, selectedFolderId, unreadOnly, debouncedSearch, allFolders]);
  const messagesQuery = useMessages(filters);
  const [railOpen, setRailOpen] = useState(false);
  const layoutRef = useRef<HTMLDivElement>(null);
  const drawerTrigger = useRef<HTMLElement | null>(null);
  const [layoutWidth, setLayoutWidth] = useState(0);
  const savedRailWidth = useLayoutStore((s) => s.railWidth);
  const savedListWidth = useLayoutStore((s) => s.listWidth);
  const railMax = Math.max(paneBounds.railWidth.min, Math.min(paneBounds.railWidth.max, Math.floor(layoutWidth * .26)));
  const listMax = Math.max(paneBounds.listWidth.min, Math.min(paneBounds.listWidth.max, Math.floor(layoutWidth * .40)));
  const railWidth = Math.min(savedRailWidth, railMax);
  const listWidth = Math.min(savedListWidth, listMax);

  useEffect(() => {
    const layout = layoutRef.current;
    if (!layout) return;
    const observer = new ResizeObserver(([entry]) => setLayoutWidth(entry.contentRect.width));
    observer.observe(layout);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    const desktop = window.matchMedia("(min-width: 1024px)");
    const closeOnDesktop = () => { if (desktop.matches) setRailOpen(false); };
    desktop.addEventListener("change", closeOnDesktop);
    return () => desktop.removeEventListener("change", closeOnDesktop);
  }, []);

  function returnToList() {
    setSelectedMessageId(null);
    const previousId = selectedMessageId;
    requestAnimationFrame(() => {
      const row = layoutRef.current?.querySelector<HTMLElement>(`[data-msg-row="${previousId}"]`);
      const search = layoutRef.current?.querySelector<HTMLElement>('#message-search');
      (row ?? search)?.focus({ preventScroll: true });
    });
  }

  const messages = useMemo(() => {
    const unfilteredPages: MessageListPage[] = [];
    if (filters.unreadOnly) {
      const unfiltered = { ...filters, unreadOnly: false };
      const snapshots = cache.getQueriesData<InfiniteData<MessageListPage>>({
        queryKey: mailKeys.pages(unfiltered),
      });
      const local = cache.getQueryData<InfiniteData<MessageListPage>>(mailKeys.local(unfiltered, messagesQuery.membership));
      for (const data of [...snapshots.map(([, data]) => data), local]) {
        unfilteredPages.push(...(data?.pages ?? []));
      }
    }
    const folderIds = new Set(messagesQuery.membership.split(",").filter(Boolean).map(Number));
    return selectVisibleMessages(messagesQuery.data?.pages ?? [], unfilteredPages, folderIds, filters.unreadOnly, queue);
  }, [cache, filters, messagesQuery.data, messagesQuery.membership, queue]);
  const markAllTargets = accounts.flatMap((account) => {
    if (!account.is_active || (selectedAccountId !== null && account.id !== selectedAccountId)) return [];
    const folderIds = account.folders.filter((folder) =>
      selectedFolderId === null ? folder.is_inbox : folder.id === selectedFolderId
    ).map((folder) => folder.id);
    return folderIds.length ? [{ accountId: account.id, folderId: selectedFolderId, folderIds }] : [];
  });
  const selectedAccount = accounts.find((account) => account.id === selectedAccountId);
  const selectedFolder = selectedAccount?.folders.find((folder) => folder.id === selectedFolderId);
  const bulkScope = selectedFolder ? `${selectedAccount?.name} / ${selectedFolder.display_name || selectedFolder.imap_path}` :
    selectedAccount ? `${selectedAccount.name} inboxes` : "All active inboxes";
  const targetFolderIds = new Set(markAllTargets.flatMap((target) => target.folderIds));
  useEffect(() => {
    if (selectedFolderId !== null && projectedAccounts && !projectedAccounts.some((account) =>
      account.folders.some((folder) => folder.id === selectedFolderId))) {
      setSelectedFolderId(null);
      setSelectedMessageId(null);
    }
  }, [projectedAccounts, selectedFolderId, setSelectedFolderId, setSelectedMessageId]);

  const handleDelete = useCallback((message: MessageDetail | MessageSummary) => {
    enqueueDelete(cachedMessageSummary(cache, message.id) ?? message);
    if (useUiStore.getState().selectedMessageId === message.id) setSelectedMessageId(null);
  }, [cache, setSelectedMessageId]);

  const handleMarkRead = useCallback((message: MessageSummary, seen: boolean) => {
    enqueueSeen(cachedMessageSummary(cache, message.id) ?? message, seen);
  }, [cache]);

  const { fetchNextPage } = messagesQuery;
  const handleLoadMore = useCallback(() => { void fetchNextPage(); }, [fetchNextPage]);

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
    <div ref={layoutRef} className="mail-layout" style={{
      "--rail-width": `${railWidth}px`, "--list-width": `${listWidth}px`,
    } as CSSProperties}>
      <div id="account-rail" className="hidden min-h-0 min-w-0 lg:block">{rail}</div>
      <PaneResizer pane="railWidth" label="Resize accounts and folders" panelId="account-rail" width={railWidth} max={railMax} />
      {/* Below lg the rail becomes a drawer; Radix supplies focus trap and Esc. */}
      <Dialog.Root open={railOpen} onOpenChange={setRailOpen}>
        <Dialog.Portal>
          <Dialog.Overlay className="fixed inset-0 z-40 drawer-overlay lg:hidden" />
          <Dialog.Content
            aria-describedby={undefined}
            className="fixed inset-y-0 left-0 z-40 w-[min(90vw,20rem)] p-2 lg:hidden"
            onCloseAutoFocus={(event) => {
              event.preventDefault();
              drawerTrigger.current?.focus();
            }}
          >
            <Dialog.Title className="sr-only">Accounts and folders</Dialog.Title>
            <Dialog.Close className="glass-button rail-target absolute right-4 top-4 z-10">Close</Dialog.Close>
            {rail}
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>
      {/* Below lg only one pane is visible: the list, or the message once one is open. */}
      <div
        id="message-list-panel" className={`glass-panel min-h-0 min-w-0 overflow-hidden ${
          selectedMessageId !== null ? "hidden lg:block" : ""
        }`}
      >
        <MessageList
          messages={messages}
          scopeKey={JSON.stringify(filters)}
          showAccount={selectedAccountId === null}
          offline={!online}
          selectedId={selectedMessageId}
          onSelect={setSelectedMessageId}
          onLoadMore={handleLoadMore}
          hasMore={!!messagesQuery.hasNextPage && !messagesQuery.isFetching}
          isLoading={messagesQuery.isLoading}
          checking={messagesQuery.checking}
          progress={messagesQuery.progress}
          warning={messagesQuery.warning}
          allFolders={allFolders}
          canSearchAllFolders={selectedFolderId === null}
          searching={searching}
          bulkScope={bulkScope}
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
          onMarkRead={handleMarkRead}
          onMarkAllRead={() => { if (!searching) enqueueMarkAll(markAllTargets); }}
          markAllPending={markAllPending(queue, selectedAccountId, selectedFolderId)}
          onDelete={handleDelete}
          onOpenRail={(trigger) => {
            drawerTrigger.current = trigger;
            setRailOpen(true);
          }}
        />
      </div>
      <PaneResizer pane="listWidth" label="Resize message list" panelId="message-list-panel" width={listWidth} max={listMax} />
      <div
        className={`glass-panel min-h-0 min-w-0 overflow-hidden ${
          selectedMessageId === null ? "hidden lg:block" : ""
        }`}
      >
        <MessageReadingPane
          key={selectedMessageId}
          messageId={selectedMessageId}
          onDelete={handleDelete}
          onBack={returnToList}
        />
      </div>
    </div>
  );
}
