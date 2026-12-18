import { memo } from "react";

import type { MessageSummary } from "../api/types";
import { MailIcon, MailOpenIcon, PaperclipIcon, TrashIcon } from "./icons";

const timeFormat = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit" });
const dateFormat = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric" });

function formatDate(iso: string | null, today: string): string {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "Invalid Date";
  const sameDay = date.toDateString() === today;
  return (sameDay ? timeFormat : dateFormat).format(date);
}

export default memo(function MessageListItem({
  message,
  today,
  showAccount,
  onFocus,
  selected,
  tabbable,
  onClick,
  onMarkRead,
  onDelete,
}: {
  message: MessageSummary;
  today: string;
  showAccount: boolean;
  onFocus: (id: number) => void;
  selected: boolean;
  /* Roving tabindex: exactly one row button in the list is in the tab order;
     the rest are reached with arrow keys (handled by MessageList). */
  tabbable: boolean;
  onClick: (id: number) => void;
  onMarkRead: (message: MessageSummary, seen: boolean) => void;
  onDelete: (message: MessageSummary) => void;
}) {
  return (
    <li
      onFocus={() => onFocus(message.id)}
      className={`message-row group flex items-start gap-1 border-l-[3px] px-2 ${
        selected ? "border-indigo-600 bg-[var(--ui-selected)] dark:border-indigo-400" : "border-transparent glass-hover"
      }`}
    >
      <button
        onClick={() => onMarkRead(message, !message.is_seen)}
        tabIndex={-1}
        title={message.is_seen ? "Mark as unread" : "Mark as read"}
        aria-label={message.is_seen ? "Mark as unread" : "Mark as read"}
        className="grid min-h-11 w-8 shrink-0 place-items-center rounded text-gray-600 opacity-0 [@media(pointer:coarse)]:w-11 dark:text-gray-300 hover:text-indigo-600 focus:opacity-100 group-hover:opacity-100 group-focus-within:opacity-100 [@media(hover:none)]:opacity-100 dark:hover:text-indigo-400"
      >
        {message.is_seen ? <MailIcon /> : <MailOpenIcon />}
      </button>
      <button
        onClick={() => onClick(message.id)}
        onKeyDown={(e) => {
          if (e.key === "Delete") {
            e.preventDefault();
            onDelete(message);
          }
        }}
        data-msg-row={message.id}
        tabIndex={tabbable ? 0 : -1}
        aria-current={selected ? "true" : undefined}
        className="flex min-h-11 min-w-0 flex-1 cursor-pointer items-start gap-2 rounded text-left"
      >
        <span aria-hidden="true" className={`mt-1.5 h-2 w-2 shrink-0 rounded-full ${message.is_seen ? "" : "bg-indigo-600 dark:bg-indigo-400"}`} />
        <span className="sr-only">
          {message.is_seen ? "Read. " : "Unread. "}
          {!showAccount && `Account ${message.account_name}.`}
          {message.has_attachments ? " Has attachments." : ""}
        </span>
        <span className="min-w-0 flex-1">
          <span className="flex items-baseline justify-between gap-2">
            <span
              className={`truncate text-sm ${message.is_seen ? "font-normal text-gray-700 dark:text-gray-300" : "font-semibold text-gray-900 dark:text-white"}`}
            >
              {message.from_name || message.from_addr || "(unknown sender)"}
            </span>
            <span className="shrink-0 text-xs text-gray-600 dark:text-gray-300">
              {formatDate(message.date_sent, today)}
            </span>
          </span>
          <span
            className={`block truncate text-sm ${message.is_seen ? "text-gray-600 dark:text-gray-400" : "font-medium text-gray-900 dark:text-white"}`}
          >
            {message.subject || "(no subject)"}
          </span>
          {message.snippet?.trim() && (
            <span className="message-snippet block truncate text-xs text-gray-600 dark:text-gray-300">{message.snippet}</span>
          )}
          {showAccount && (
            <span className="mt-1 flex min-w-0 items-center gap-1.5 text-xs text-gray-600 dark:text-gray-300">
              <span aria-hidden="true" className="h-2 w-2 shrink-0 rounded-sm" style={{ backgroundColor: message.account_color }} />
              <span className="truncate" title={message.account_name}>{message.account_name}</span>
            </span>
          )}
        </span>
      </button>
      {message.has_attachments && (
        <span className="mt-1.5 shrink-0 text-gray-500 dark:text-gray-400" title="Has attachments">
          <PaperclipIcon className="h-3.5 w-3.5" />
        </span>
      )}
      <button
        onClick={() => onDelete(message)}
        tabIndex={-1}
        title="Delete"
        aria-label="Delete message"
        className="grid min-h-11 w-8 shrink-0 place-items-center rounded text-gray-600 opacity-0 [@media(pointer:coarse)]:w-11 dark:text-gray-300 hover:text-red-600 focus:opacity-100 group-hover:opacity-100 group-focus-within:opacity-100 [@media(hover:none)]:opacity-100 dark:hover:text-red-400"
      >
        <TrashIcon />
      </button>
    </li>
  );
});
