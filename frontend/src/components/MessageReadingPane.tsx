import { useEffect, useMemo, useRef, useState } from "react";

import type { MessageDetail } from "../api/types";
import { api } from "../api/client";
import { toast } from "../store/toastStore";
import { useMessage } from "../api/useMessages";
import { useUiStore } from "../store/uiStore";
import { ArrowLeftIcon, PaperclipIcon } from "./icons";
import ConfirmDialog from "./ConfirmDialog";
import { escapeHtml, messageBody, readingDocument } from "./messageHtml";
import Skeleton from "./Skeleton";

function buildQuotedHtml(detail: MessageDetail) {
  const who = detail.from_name || detail.from_addr || "them";
  const when = detail.date_sent ? new Date(detail.date_sent).toLocaleString() : "";
  const { html: body } = messageBody(detail);
  return `<p>On ${when}, ${escapeHtml(who)} wrote:</p><blockquote style="border-left:2px solid #ccc;padding-left:10px;margin-left:0;color:#555;">${body}</blockquote>`;
}

function buildForwardedHtml(detail: MessageDetail) {
  const from = detail.from_name
    ? `${detail.from_name} <${detail.from_addr ?? ""}>`
    : (detail.from_addr ?? "");
  const when = detail.date_sent ? new Date(detail.date_sent).toLocaleString() : "";
  const { html: body } = messageBody(detail);
  return `<p><br></p><p>---------- Forwarded message ---------</p><p><strong>From:</strong> ${escapeHtml(from)}<br><strong>Date:</strong> ${escapeHtml(when)}<br><strong>Subject:</strong> ${escapeHtml(detail.subject ?? "")}<br><strong>To:</strong> ${escapeHtml(detail.to_addrs.join(", "))}</p>${body}`;
}

const attachmentSize = new Intl.NumberFormat(undefined, { maximumFractionDigits: 1 });

function formatAttachmentSize(bytes: number | null) {
  if (bytes == null || bytes < 0) return null;
  if (bytes < 1024) return `${attachmentSize.format(bytes)} B`;
  if (bytes < 1024 ** 2) return `${attachmentSize.format(bytes / 1024)} KiB`;
  if (bytes < 1024 ** 3) return `${attachmentSize.format(bytes / 1024 ** 2)} MiB`;
  return `${attachmentSize.format(bytes / 1024 ** 3)} GiB`;
}

export default function MessageReadingPane({
  messageId,
  onDelete,
  onBack,
}: {
  messageId: number | null;
  onDelete: (message: MessageDetail) => void;
  /* Below lg the pane replaces the list, so it needs a way back. */
  onBack: () => void;
}) {
  const { data: detail, isLoading, isError, error, fetchStatus, refetch } = useMessage(messageId);
  const openReply = useUiStore((s) => s.openReply);
  const openForward = useUiStore((s) => s.openForward);

  const [images, setImages] = useState(false);
  const [confirmForward, setConfirmForward] = useState(false);
  const body = useMemo(() => detail && messageBody(detail, { images }), [detail, images]);
  const plainText = !detail?.html_body;
  const bodyDocument = useMemo(() => body && readingDocument(body.html, images, plainText), [body, images, plainText]);
  const backRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    backRef.current?.focus({ preventScroll: true });
    function focusBackOnMobile(event: MediaQueryListEvent) {
      if (event.matches) backRef.current?.focus({ preventScroll: true });
    }
    const mobile = window.matchMedia("(width < 1024px)");
    mobile.addEventListener("change", focusBackOnMobile);
    return () => mobile.removeEventListener("change", focusBackOnMobile);
  }, [isLoading]);

  const backButton = (
    <button
      ref={backRef}
      onClick={onBack}
      aria-label="Back to message list"
      className="grid h-11 w-11 shrink-0 place-items-center rounded text-gray-600 dark:text-gray-300 lg:hidden"
    >
      <ArrowLeftIcon />
    </button>
  );

  if (messageId === null) {
    return (
      <div className="flex h-full items-center justify-center text-sm text-gray-600 dark:text-gray-300">
        Select a message to read it
      </div>
    );
  }

  if ((isError || fetchStatus === "paused") && !detail) {
    return (
      <div role="alert" className="flex h-full flex-col items-center justify-center gap-3 p-6 text-center">
        <p>{fetchStatus === "paused" ? "This message is unavailable offline." :
          error instanceof Error ? error.message : "Could not load this message."}</p>
        {fetchStatus !== "paused" && <button onClick={() => refetch()} className="glass-button">Retry</button>}
        <button ref={backRef} onClick={onBack} className="glass-button min-h-11">Back to message list</button>
      </div>
    );
  }

  if (isLoading || !detail || !body) {
    return (
      <div aria-label="Loading message" role="status" className="flex h-full flex-col">
        {backButton}
        <div className="glass-divider space-y-2.5 border-b px-6 py-4">
          <Skeleton className="h-5 w-1/2" />
          <Skeleton className="h-3.5 w-2/3" />
          <Skeleton className="h-3 w-1/3" />
        </div>
        <div className="space-y-3 px-6 py-5">
          <Skeleton className="h-3.5 w-full" />
          <Skeleton className="h-3.5 w-11/12" />
          <Skeleton className="h-3.5 w-4/5" />
          <Skeleton className="h-3.5 w-2/3" />
        </div>
      </div>
    );
  }

  const forward = () =>
    openForward({
      sourceMessageId: detail.id,
      defaultAccountId: detail.account_id,
      defaultTo: [],
      defaultSubject: /^Fwd:/i.test(detail.subject ?? "")
        ? (detail.subject ?? "")
        : `Fwd: ${detail.subject ?? ""}`,
      quotedHtml: buildForwardedHtml(detail),
    });

  return (
    <div className="flex h-full flex-col">
      <ConfirmDialog
        open={confirmForward}
        onOpenChange={setConfirmForward}
        title="Forward without attachments?"
        description="The original attachments will be omitted from this forward."
        confirmLabel="Forward without attachments"
        onConfirm={forward}
      />
      <header className="glass-divider flex max-h-[45%] shrink-0 items-start overflow-y-auto border-b p-2 lg:px-5 lg:py-3">
        {backButton}
        <div className="min-w-0 flex-1 [overflow-wrap:anywhere]">
          <h2 className="text-base font-semibold leading-snug lg:text-xl">{detail.subject || "(no subject)"}</h2>
          <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-gray-600 dark:text-gray-300">
            <span className="inline-flex min-w-0 items-center gap-1.5">
              <span aria-hidden="true" className="h-2 w-2 shrink-0 rounded-sm" style={{ backgroundColor: detail.account_color }} />
              <span>{detail.account_name}</span>
            </span>
            {detail.date_sent && <time dateTime={detail.date_sent}>{new Date(detail.date_sent).toLocaleString()}</time>}
          </div>
          <details className="mt-1 text-sm">
            <summary className="min-h-11 cursor-pointer rounded py-3">
              <span className="inline-block max-w-[53%] truncate align-bottom">{detail.from_name || detail.from_addr || "(unknown sender)"}</span>
              <span className="ml-2 text-xs text-gray-600 dark:text-gray-300">Message details</span>
            </summary>
            <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-2 pb-2 text-xs">
              <dt className="font-semibold">From</dt>
              <dd>{detail.from_name && detail.from_addr ? `${detail.from_name} <${detail.from_addr}>` :
                detail.from_addr || detail.from_name || "(unknown sender)"}</dd>
              <dt className="font-semibold">To</dt>
              <dd>{detail.to_addrs.length ? detail.to_addrs.join(", ") : "Undisclosed recipients"}</dd>
              {detail.cc_addrs?.length > 0 && <>
                <dt className="font-semibold">CC</dt>
                <dd>{detail.cc_addrs.join(", ")}</dd>
              </>}
              {detail.reply_to?.length ? <>
                <dt className="font-semibold">Reply to</dt>
                <dd>{detail.reply_to.join(", ")}</dd>
              </> : null}
            </dl>
          </details>
        </div>
      </header>

      {isError && <p role="status" className="shrink-0 px-3 py-1 text-xs">Could not refresh this message. Showing the cached copy.</p>}
      <iframe title="message-body" sandbox="allow-popups allow-popups-to-escape-sandbox" srcDoc={bodyDocument ?? undefined} className="min-h-0 w-full flex-1" />

      <div className="glass-divider max-h-[40%] shrink-0 overflow-y-auto border-t px-3 lg:px-5">
        {body.hasImages && !images && (
          <div className="flex flex-wrap items-center gap-x-3 text-xs">
            <span className="text-gray-600 dark:text-gray-300">External images are blocked.</span>
            <button className="min-h-11 rounded font-medium text-indigo-700 dark:text-indigo-300" onClick={() => setImages(true)}>
              Load external images
            </button>
          </div>
        )}
        {detail.attachments.length > 0 && (
          <details className="text-sm">
            <summary className="min-h-11 cursor-pointer rounded py-3">
              Attachments ({detail.attachments.length})
            </summary>
            <ul className="space-y-1 pb-2">
              {detail.attachments.map((a) => (
                <li key={a.part_index}>
                  <a
                    href={`/api/messages/${detail.id}/attachments/${a.part_index}`}
                    className="glass-button flex min-h-11 w-full items-center gap-2 text-left"
                    download
                    onClick={async (event) => {
                      event.preventDefault();
                      try {
                        const blob = await api.download(`/api/messages/${detail.id}/attachments/${a.part_index}`);
                        const url = URL.createObjectURL(blob);
                        const link = document.createElement("a");
                        link.href = url;
                        link.download = a.filename || "attachment";
                        link.click();
                        window.setTimeout(() => URL.revokeObjectURL(url), 1000);
                      } catch (error) {
                        toast(error instanceof Error ? error.message : "Could not download attachment");
                      }
                    }}
                  >
                    <PaperclipIcon className="h-3.5 w-3.5 shrink-0" />
                    <span className="min-w-0 flex-1 [overflow-wrap:anywhere]">{a.filename || "attachment"}</span>
                    {formatAttachmentSize(a.size) && <span className="shrink-0 text-xs">{formatAttachmentSize(a.size)}</span>}
                  </a>
                </li>
              ))}
            </ul>
          </details>
        )}
      </div>

      <div aria-label="Message actions" role="group" className="glass-divider flex shrink-0 flex-wrap items-center justify-between gap-2 border-t px-3 py-2 lg:px-5">
        <div className="flex gap-2">
          <button
            onClick={() =>
              openReply({
                sourceMessageId: detail.id,
                defaultAccountId: detail.account_id,
                defaultTo: detail.reply_to?.length ? detail.reply_to : detail.from_addr ? [detail.from_addr] : [],
                defaultSubject: detail.subject?.startsWith("Re:")
                  ? detail.subject
                  : `Re: ${detail.subject ?? ""}`,
                quotedHtml: buildQuotedHtml(detail),
              })
            }
            className="glass-button-primary min-h-11"
          >
            Reply
          </button>
          <button
            onClick={() => detail.attachments.length ? setConfirmForward(true) : forward()}
            className="glass-button min-h-11"
          >
            Forward
          </button>
        </div>
        <button onClick={() => onDelete(detail)} className="glass-button-danger min-h-11">
          Delete
        </button>
      </div>
    </div>
  );
}
