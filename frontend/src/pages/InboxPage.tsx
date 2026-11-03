import * as Dialog from "@radix-ui/react-dialog";
import { useEffect, useMemo, useRef, useState } from "react";

import { useAccounts } from "../api/useAccounts";
import { api } from "../api/client";
import { ApiError } from "../api/client";
import { useDeleteMessage, useMarkAllRead, useMessages, useUpdateFlags } from "../api/useMessages";
import AccountFilterRail from "../components/AccountFilterRail";
import ComposeModal from "../components/ComposeModal";
import MessageList from "../components/MessageList";
import MessageReadingPane from "../components/MessageReadingPane";
import { toast } from "../store/toastStore";
import { useUiStore } from "../store/uiStore";

// The API delete moves the message to the server's Trash, which we can't undo
// from here - so "delete" only hides the message locally for a grace period
// and the actual API call happens once the undo window has passed.
const UNDO_WINDOW_MS = 5000;
// The API call fires slightly after the toast disappears, so a click on Undo
// at the last moment never races a delete that is already in flight.
const DELETE_COMMIT_MS = 5300;

export default function InboxPage() {
  const { data: accounts } = useAccounts();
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

  const messagesQuery = useMessages({
    accountId: selectedAccountId,
    folderId: selectedFolderId,
    unreadOnly,
    search: debouncedSearch,
    allFolders: allFolders && debouncedSearch.length > 0,
  });
  const updateFlags = useUpdateFlags();
  const markAllRead = useMarkAllRead();
  const deleteMessage = useDeleteMessage();
  const [pendingDeleteIds, setPendingDeleteIds] = useState<ReadonlySet<number>>(new Set());
  const deleteTimers = useRef(new Map<number, number>());
  const [railOpen, setRailOpen] = useState(false);

  const messages = useMemo(
    () => {
      const seen = new Set<number>();
      return (messagesQuery.data?.pages.flatMap((p) => p.items) ?? []).filter((message) => {
        if (pendingDeleteIds.has(message.id) || (unreadOnly && message.is_seen) || seen.has(message.id)) return false;
        seen.add(message.id);
        return true;
      });
    },
    [messagesQuery.data, pendingDeleteIds, unreadOnly]
  );
  useEffect(() => {
    if (selectedFolderId !== null && accounts && !accounts.some((account) =>
      account.folders.some((folder) => folder.id === selectedFolderId))) {
      setSelectedFolderId(null);
      setSelectedMessageId(null);
    }
  }, [accounts, selectedFolderId, setSelectedFolderId, setSelectedMessageId]);

  function removePending(id: number) {
    setPendingDeleteIds((prev) => {
      const next = new Set(prev);
      next.delete(id);
      return next;
    });
  }

  function handleDelete(id: number) {
    if (deleteTimers.current.has(id)) return;
    setPendingDeleteIds((prev) => new Set(prev).add(id));
    if (selectedMessageId === id) setSelectedMessageId(null);
    deleteTimers.current.set(
      id,
      window.setTimeout(() => commitDelete(id), DELETE_COMMIT_MS)
    );
    toast("Message deleted", {
      actionLabel: "Undo",
      onAction: () => undoDelete(id),
      duration: UNDO_WINDOW_MS,
    });
  }

  function undoDelete(id: number) {
    const timer = deleteTimers.current.get(id);
    if (timer !== undefined) window.clearTimeout(timer);
    deleteTimers.current.delete(id);
    removePending(id);
  }

  async function commitDelete(id: number) {
    deleteTimers.current.delete(id);
    try {
      await deleteMessage.mutateAsync(id);
      if (useUiStore.getState().selectedMessageId === id) setSelectedMessageId(null);
    } catch (err) {
      toast(err instanceof ApiError ? err.message : "Failed to delete message");
    } finally {
      removePending(id);
    }
  }

  const rail = (
    <AccountFilterRail
      accounts={accounts ?? []}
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
          hasUnread={(accounts ?? []).filter((account) => selectedAccountId == null || account.id === selectedAccountId)
            .some((account) => account.folders.some((folder) =>
              (selectedFolderId != null ? folder.id === selectedFolderId : folder.is_inbox) && folder.unread_count > 0))}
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
          onMarkRead={(id, seen) => updateFlags.mutate({ id, seen })}
          onMarkAllRead={() =>
            markAllRead.mutate({ accountId: selectedAccountId, folderId: selectedFolderId })
          }
          markAllPending={markAllRead.isPending}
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
          messageId={selectedMessageId}
          onDelete={handleDelete}
          onBack={() => setSelectedMessageId(null)}
        />
      </div>
      <ComposeModal />
    </div>
  );
}
