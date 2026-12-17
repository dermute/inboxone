import * as Dialog from "@radix-ui/react-dialog";
import { useEditor, EditorContent } from "@tiptap/react";
import StarterKit from "@tiptap/starter-kit";
import { useEffect, useRef, useState } from "react";

import { useAccounts } from "../api/useAccounts";
import { ApiError } from "../api/client";
import { useForward, useReply, type SendResult } from "../api/useMessages";
import { useUiStore } from "../store/uiStore";
import ConfirmDialog from "./ConfirmDialog";
import { XIcon } from "./icons";

function parseAddrs(raw: string): string[] {
  return raw
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
}

export default function ComposeModal() {
  const compose = useUiStore((s) => s.compose);
  const closeCompose = useUiStore((s) => s.closeCompose);
  const { data: accounts } = useAccounts();
  const reply = useReply();
  const forward = useForward();
  const sendMutation = compose.mode === "forward" ? forward : reply;

  const [accountId, setAccountId] = useState<number | null>(null);
  const [to, setTo] = useState("");
  const [cc, setCc] = useState("");
  const [subject, setSubject] = useState("");
  const [sendError, setSendError] = useState<string | null>(null);
  const [sendResult, setSendResult] = useState<SendResult | null>(null);
  const [confirmDiscard, setConfirmDiscard] = useState(false);
  const dirtyRef = useRef(false);
  const sendingRef = useRef(false);
  const mailboxRevisions = useRef(new Map<number, number>());

  const editor = useEditor({
    extensions: [StarterKit],
    content: "",
    onUpdate: () => {
      dirtyRef.current = true;
    },
  });

  useEffect(() => {
    if (!compose.open) return;
    mailboxRevisions.current = new Map(accounts?.map((account) => [account.id, account.mailbox_revision]));
    setAccountId(compose.defaultAccountId);
    setTo(compose.defaultTo.join(", "));
    setCc("");
    setSubject(compose.defaultSubject);
    setSendError(null);
    setSendResult(null);
    setConfirmDiscard(false);
    // setContent doesn't emit an update event, so this doesn't mark the draft dirty.
    editor?.commands.setContent(`<p></p>${compose.quotedHtml}`);
    dirtyRef.current = false;
  }, [compose.open]);

  useEffect(() => {
    if (!compose.open || accountId === null) return;
    const openedRevision = mailboxRevisions.current.get(accountId);
    const currentRevision = accounts?.find((account) => account.id === accountId)?.mailbox_revision;
    if (openedRevision !== undefined && currentRevision !== undefined && openedRevision !== currentRevision) {
      closeCompose();
    }
  }, [accountId, accounts, closeCompose, compose.open]);

  if (!compose.open) return null;

  function markDirty() {
    dirtyRef.current = true;
  }

  // Esc, overlay click, the X, and Cancel all land here - a dirty draft asks
  // for confirmation instead of being silently thrown away.
  function requestClose() {
    if (sendingRef.current) return;
    if (dirtyRef.current) setConfirmDiscard(true);
    else closeCompose();
  }

  async function handleSend() {
    if (!compose.sourceMessageId || !editor || sendResult?.sent || sendingRef.current) return;
    const toAddrs = parseAddrs(to);
    if (toAddrs.length === 0) {
      setSendError("Add at least one recipient.");
      return;
    }
    setSendError(null);
    setSendResult(null);
    sendingRef.current = true;
    try {
      const result = await sendMutation.mutateAsync({
        id: compose.sourceMessageId,
        accountId: accountId ?? undefined,
        mailboxRevision: accountId === null ? undefined : mailboxRevisions.current.get(accountId),
        to: toAddrs,
        cc: parseAddrs(cc),
        subject,
        bodyHtml: editor.getHTML(),
      });
      if (!result.sent) {
        dirtyRef.current = true;
        setSendResult(result);
      } else if (result.warning || result.rejected_recipients.length > 0) {
        dirtyRef.current = false;
        setSendResult(result);
      } else {
        dirtyRef.current = false;
        closeCompose();
      }
    } catch (err) {
      setSendError(err instanceof ApiError ? err.message : "Message submission failed.");
    } finally {
      sendingRef.current = false;
    }
  }

  const accepted = sendResult?.sent === true;

  return (
    <Dialog.Root open={compose.open} onOpenChange={(open) => !open && requestClose()}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 bg-black/20 backdrop-blur-sm" />
        <Dialog.Content className="glass-panel fixed left-1/2 top-1/2 flex h-[80vh] w-full max-w-2xl -translate-x-1/2 -translate-y-1/2 flex-col overflow-hidden">
          <div className="glass-divider flex items-center justify-between border-b px-5 py-3">
            <Dialog.Title className="font-medium">
              {accepted ? "Message accepted by server" : compose.mode === "forward" ? "Forward message" : "Reply"}
            </Dialog.Title>
            <Dialog.Description className="sr-only">
              Write and send a {compose.mode} of this message.
            </Dialog.Description>
            <Dialog.Close
              aria-label="Close"
              className="rounded p-1 text-gray-500 hover:text-gray-700 dark:text-gray-400 dark:hover:text-gray-200"
            >
              <XIcon />
            </Dialog.Close>
          </div>

          {sendMutation.isPending && <p role="status" className="px-5 py-2 text-sm">Sending…</p>}
          {sendResult && (
            <div role="alert" className="max-h-40 shrink-0 space-y-2 overflow-auto px-5 py-3 text-sm">
              <p>
                {accepted
                  ? sendResult.rejected_recipients.length > 0
                    ? "The sending server accepted the message for delivery to the remaining recipients."
                    : "The sending server accepted the message for delivery."
                  : "The sending server rejected every recipient. Edit the addresses before trying again."}
              </p>
              {sendResult.rejected_recipients.length > 0 && (
                <>
                  <p>Rejected recipients</p>
                  <ul className="list-disc break-all pl-5">
                    {sendResult.rejected_recipients.map((address) => (
                      <li key={address}>{address}</li>
                    ))}
                  </ul>
                </>
              )}
              {sendResult.warning && <p>{sendResult.warning}</p>}
            </div>
          )}
          {!accepted && (
            <>
              <div className="space-y-2 px-5 py-3">
                <div className="flex items-center gap-2 text-sm">
                  <label htmlFor="compose-from" className="w-16 text-gray-600 dark:text-gray-400">
                    From
                  </label>
                  <select
                    id="compose-from"
                    value={accountId ?? ""}
                    onChange={(e) => {
                      setAccountId(Number(e.target.value));
                      markDirty();
                    }}
                    className="input flex-1"
                  >
                    {accounts?.map((a) => (
                      <option key={a.id} value={a.id}>
                        {a.name}
                      </option>
                    ))}
                  </select>
                </div>
                <div className="flex items-center gap-2 text-sm">
                  <label htmlFor="compose-to" className="w-16 text-gray-600 dark:text-gray-400">
                    To
                  </label>
                  <input
                    id="compose-to"
                    value={to}
                    onChange={(e) => {
                      setTo(e.target.value);
                      markDirty();
                    }}
                    className="input flex-1"
                  />
                </div>
                <div className="flex items-center gap-2 text-sm">
                  <label htmlFor="compose-cc" className="w-16 text-gray-600 dark:text-gray-400">
                    Cc
                  </label>
                  <input
                    id="compose-cc"
                    value={cc}
                    onChange={(e) => {
                      setCc(e.target.value);
                      markDirty();
                    }}
                    className="input flex-1"
                  />
                </div>
                <div className="flex items-center gap-2 text-sm">
                  <label htmlFor="compose-subject" className="w-16 text-gray-600 dark:text-gray-400">
                    Subject
                  </label>
                  <input
                    id="compose-subject"
                    value={subject}
                    onChange={(e) => {
                      setSubject(e.target.value);
                      markDirty();
                    }}
                    className="input flex-1"
                  />
                </div>
              </div>

              <div className="flex-1 overflow-y-auto glass-divider border-t px-5 py-3">
                <EditorContent editor={editor} className="prose prose-sm max-w-none dark:prose-invert" />
              </div>
            </>
          )}

          <div className="glass-divider flex items-center justify-between gap-2 border-t px-5 py-3">
            <p role="alert" className="min-w-0 truncate text-sm text-red-600 dark:text-red-400">
              {sendError}
            </p>
            <div className="flex shrink-0 gap-2">
              <button onClick={requestClose} className="glass-button">
                {accepted ? "Close" : "Cancel"}
              </button>
              {!accepted && (
                <button
                  onClick={handleSend}
                  disabled={sendMutation.isPending}
                  className="glass-button-primary"
                >
                  {sendMutation.isPending ? "Sending..." : "Send"}
                </button>
              )}
            </div>
          </div>

          <ConfirmDialog
            open={confirmDiscard}
            onOpenChange={setConfirmDiscard}
            title="Discard draft?"
            description="Your message hasn't been sent and will be lost."
            confirmLabel="Discard"
            cancelLabel="Keep editing"
            destructive
            onConfirm={closeCompose}
          />
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
