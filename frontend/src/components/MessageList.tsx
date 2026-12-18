import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";

import type { MessageSummary } from "../api/types";
import { MenuIcon } from "./icons";
import MessageListItem from "./MessageListItem";
import Skeleton from "./Skeleton";

// Route changes share these offsets until the browser leaves the authenticated session.
const scrollPositions = new Map<string, number>();

export default function MessageList({
  messages,
  scopeKey,
  showAccount,
  offline,
  selectedId,
  onSelect,
  onLoadMore,
  hasMore,
  isLoading,
  checking,
  progress,
  warning,
  allFolders,
  canSearchAllFolders,
  searching,
  bulkScope,
  onAllFoldersChange,
  hasUnread,
  searchQuery,
  onSearchQueryChange,
  unreadOnly,
  onUnreadOnlyChange,
  onMarkRead,
  onMarkAllRead,
  markAllPending,
  onDelete,
  onOpenRail,
}: {
  messages: MessageSummary[];
  scopeKey: string;
  showAccount: boolean;
  offline: boolean;
  selectedId: number | null;
  onSelect: (id: number) => void;
  onLoadMore: () => void;
  hasMore: boolean;
  isLoading: boolean;
  checking: boolean;
  progress: string | null;
  warning: string | null;
  allFolders: boolean;
  canSearchAllFolders: boolean;
  searching: boolean;
  bulkScope: string;
  onAllFoldersChange: (value: boolean) => void;
  hasUnread: boolean;
  searchQuery: string;
  onSearchQueryChange: (query: string) => void;
  unreadOnly: boolean;
  onUnreadOnlyChange: (enabled: boolean) => void;
  onMarkRead: (message: MessageSummary, seen: boolean) => void;
  onMarkAllRead: () => void;
  markAllPending: boolean;
  onDelete: (message: MessageSummary) => void;
  onOpenRail: (trigger: HTMLButtonElement) => void;
}) {
  const scrollRef = useRef<HTMLUListElement>(null);
  const [focusedRow, setFocusedRow] = useState<{ scope: string; id: number } | null>(null);
  const hasMessages = messages.length > 0;
  useLayoutEffect(() => {
    const list = scrollRef.current;
    if (list && hasMessages) list.scrollTop = scrollPositions.get(scopeKey) ?? 0;
  }, [scopeKey, hasMessages]);

  const sentinelRef = useRef<HTMLLIElement>(null);

  useEffect(() => {
    const el = sentinelRef.current;
    if (!el) return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries[0].isIntersecting && hasMore && !checking) onLoadMore();
      },
      { root: scrollRef.current, rootMargin: "200px" }
    );
    observer.observe(el);
    return () => observer.disconnect();
  }, [hasMessages, hasMore, onLoadMore, checking]);

  const preferredId = focusedRow?.scope === scopeKey ? focusedRow.id : selectedId;
  const tabbableId = messages.some((m) => m.id === preferredId) ? preferredId : messages[0]?.id;
  const today = new Date().toDateString();
  const handleRowFocus = useCallback((id: number) => {
    setFocusedRow((previous) =>
      previous?.scope === scopeKey && previous.id === id ? previous : { scope: scopeKey, id });
  }, [scopeKey]);

  function handleListKeyDown(e: React.KeyboardEvent<HTMLUListElement>) {
    const active = document.activeElement;
    if (!(active instanceof HTMLElement)) return;

    if (["ArrowDown", "ArrowUp", "Home", "End"].includes(e.key)) {
      const { firstElementChild, lastElementChild } = e.currentTarget;
      const row = active.closest("li");
      let next = firstElementChild;
      if (e.key === "End") next = lastElementChild?.previousElementSibling ?? null;
      else if (row && e.key === "ArrowDown") next = row.nextElementSibling;
      else if (row && e.key === "ArrowUp") next = row.previousElementSibling;
      const button = next?.querySelector<HTMLElement>("[data-msg-row]") ??
        row?.querySelector<HTMLElement>("[data-msg-row]");
      if (!button) return;
      e.preventDefault();
      button.focus();
      button.scrollIntoView({ block: "nearest" });
    } else if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
      // Move between the controls of the focused row (mark-read, open, delete).
      const row = active.closest("li");
      if (!row) return;
      const controls = Array.from(row.querySelectorAll<HTMLElement>("button"));
      const currentIndex = controls.indexOf(active);
      if (currentIndex === -1) return;
      const next =
        e.key === "ArrowRight"
          ? Math.min(currentIndex + 1, controls.length - 1)
          : Math.max(currentIndex - 1, 0);
      e.preventDefault();
      controls[next].focus();
    }
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex shrink-0 items-center gap-2 px-3 pt-2">
        <button
          onClick={(event) => onOpenRail(event.currentTarget)}
          aria-label="Open accounts and folders"
          className="grid h-11 w-11 shrink-0 place-items-center rounded text-gray-600 dark:text-gray-300 lg:hidden"
        >
          <MenuIcon />
        </button>
        <label htmlFor="message-search" className="sr-only">
          Search messages
        </label>
        <input
          id="message-search"
          type="search"
          value={searchQuery}
          onChange={(event) => onSearchQueryChange(event.target.value)}
          placeholder="Search messages"
          maxLength={200}
          className="input min-h-11 min-w-0 flex-1 text-sm"
        />
      </div>
      <div className="glass-divider flex flex-wrap items-center justify-between gap-x-3 border-b px-3 text-sm">
        <label className="flex min-h-11 shrink-0 cursor-pointer items-center gap-1.5 text-xs text-gray-600 dark:text-gray-300">
          <input
            type="checkbox"
            checked={unreadOnly}
            onChange={(event) => onUnreadOnlyChange(event.target.checked)}
            className="h-3.5 w-3.5 accent-indigo-600"
          />
          Unread
        </label>
        <button
          onClick={onMarkAllRead}
          disabled={!hasUnread || markAllPending || searching}
          aria-describedby="mark-all-scope"
          className="min-h-11 shrink-0 text-xs font-medium text-indigo-600 hover:text-indigo-800 disabled:cursor-default disabled:text-gray-400 dark:text-indigo-400 dark:hover:text-indigo-300 dark:disabled:text-gray-600"
        >
          Mark all as read
        </button>
      </div>
      <p id="mark-all-scope" className="px-3 pt-2 text-xs [overflow-wrap:anywhere] text-gray-600 dark:text-gray-300">
        {searching ? "Mark all as read is unavailable during search." : bulkScope}
      </p>
      {searching && canSearchAllFolders && (
        <label className="flex min-h-11 cursor-pointer items-center gap-2 px-3 text-xs text-gray-600 dark:text-gray-300">
          <input type="checkbox" checked={allFolders} onChange={(event) => onAllFoldersChange(event.target.checked)} />
          Search all folders
        </label>
      )}
      {offline && <p role="status" className="px-3 py-2 text-xs">Offline. Showing cached messages.</p>}
      {warning && <p role="alert" className="max-h-24 overflow-y-auto px-3 py-2 text-xs text-amber-700 dark:text-amber-300">{warning}</p>}
      {isLoading && !offline ? (
        <div
          aria-label="Loading messages"
          role="status"
          className="flex-1 divide-y divide-black/[0.06] overflow-hidden dark:divide-white/10"
        >
          {Array.from({ length: 8 }, (_, i) => (
            <div key={i} className="space-y-2 px-4 py-3">
              <div className="flex justify-between gap-2">
                <Skeleton className="h-3.5 w-1/3" />
                <Skeleton className="h-3 w-10" />
              </div>
              <Skeleton className="h-3.5 w-2/3" />
              <Skeleton className="h-3 w-5/6" />
            </div>
          ))}
        </div>
      ) : messages.length === 0 ? (
        <div className="flex flex-1 items-center justify-center px-8 text-center text-sm text-gray-600 dark:text-gray-300">
          {offline ? "No cached messages in this view." :
            checking ? "Loading messages…" :
            warning ? "No messages available from the folders checked." :
            searching || unreadOnly ? "No messages match these filters." : "No messages in this mailbox."}
        </div>
      ) : (
        <ul
          ref={scrollRef}
          onScroll={(event) => {
            const list = event.currentTarget;
            if (list.clientHeight === 0) return;
            scrollPositions.delete(scopeKey);
            scrollPositions.set(scopeKey, list.scrollTop);
            if (scrollPositions.size > 20) {
              const oldest = scrollPositions.keys().next().value;
              if (oldest !== undefined) scrollPositions.delete(oldest);
            }
          }}
          role="list"
          aria-label="Messages"
          onKeyDown={handleListKeyDown}
          className="min-h-0 flex-1 divide-y divide-black/[0.06] overflow-y-auto dark:divide-white/10"
        >
          {messages.map((m) => (
            <MessageListItem
              key={m.id}
              message={m}
              today={today}
              showAccount={showAccount}
              onFocus={handleRowFocus}
              selected={m.id === selectedId}
              tabbable={m.id === tabbableId}
              onClick={onSelect}
              onMarkRead={onMarkRead}
              onDelete={onDelete}
            />
          ))}
          <li ref={sentinelRef} aria-hidden="true" className="h-4" />
        </ul>
      )}
      <div
        role="status"
        aria-label="Mailbox updates"
        aria-atomic="true"
        className={checking && !offline ? "glass-divider flex min-h-7 shrink-0 items-center border-t px-3 text-xs text-gray-600 dark:text-gray-300" : "sr-only"}
      >
        {checking && !offline && <span className="truncate">
          {searchQuery ? "Searching mail…" : "Checking for messages…"}{progress && ` ${progress}`}
        </span>}
      </div>
    </div>
  );
}
