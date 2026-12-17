import * as Dialog from "@radix-ui/react-dialog";
import { useEditor, EditorContent } from "@tiptap/react";
import StarterKit from "@tiptap/starter-kit";
import { useEffect, useRef, useState } from "react";

import { useAccounts } from "../api/useAccounts";
import { ApiError } from "../api/client";
import { useForward, useReply, type SendResult } from "../api/useMessages";
import { sessionSignal } from "../api/session";
import { type ComposeState, useUiStore } from "../store/uiStore";
import ComposeToolbar from "./ComposeToolbar";
import { mergeRecipients, parseRecipients } from "./composeRecipients";
import RecipientField, { type Recipients } from "./RecipientField";
import ConfirmDialog from "./ConfirmDialog";
import { XIcon } from "./icons";

const emptyRecipients: Recipients = { addresses: [], input: "" };

function collectRecipients({ addresses, input }: Recipients) {
  return parseRecipients([...addresses, input].join(","));
}

export default function ComposeModal() {
  const compose = useUiStore((state) => state.compose);
  return compose.open ? <ComposeDraft compose={compose} /> : null;
}

function ComposeDraft({ compose }: { compose: ComposeState }) {
  const closeCompose = useUiStore((s) => s.closeCompose);
  const { data: accounts } = useAccounts();
  const reply = useReply();
  const forward = useForward();
  const sendMutation = compose.mode === "forward" ? forward : reply;

  const [accountId, setAccountId] = useState(compose.defaultAccountId);
  const [to, setTo] = useState<Recipients>({ addresses: compose.defaultTo, input: "" });
  const [cc, setCc] = useState(emptyRecipients);
  const [bcc, setBcc] = useState(emptyRecipients);
  const [subject, setSubject] = useState(compose.defaultSubject);
  const [sendError, setSendError] = useState<string | null>(null);
  const [sendResult, setSendResult] = useState<SendResult | null>(null);
  const [confirmDiscard, setConfirmDiscard] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [pending, setPending] = useState(false);
  const sendingRef = useRef(false);
  const [mailboxRevisions] = useState(() => new Map(
    accounts?.map((account) => [account.id, account.mailbox_revision]),
  ));

  const editor = useEditor({
    extensions: [StarterKit.configure({ link: { openOnClick: false } })],
    content: `<p></p>${compose.quotedHtml}`,
    editorProps: { attributes: {
      role: "textbox",
      "aria-label": "Message body",
      "aria-multiline": "true",
      class: "min-h-36 break-words outline-none [&_blockquote]:border-l-2 [&_blockquote]:pl-3 [&_ol]:list-decimal [&_ol]:pl-6 [&_ul]:list-disc [&_ul]:pl-6",
    } },
    onUpdate: () => setDirty(true),
  });

  useEffect(() => {
    if (!dirty && !pending) return;
    function warnBeforeUnload(event: BeforeUnloadEvent) {
      if (sessionSignal.aborted) return;
      event.preventDefault();
      event.returnValue = true;
    }
    window.addEventListener("beforeunload", warnBeforeUnload);
    return () => window.removeEventListener("beforeunload", warnBeforeUnload);
  }, [dirty, pending]);

  useEffect(() => {
    if (accountId === null) return;
    const openedRevision = mailboxRevisions.get(accountId);
    const currentRevision = accounts?.find((account) => account.id === accountId)?.mailbox_revision;
    if (openedRevision !== undefined && accounts && openedRevision !== currentRevision) {
      closeCompose();
    }
  }, [accountId, accounts, closeCompose, mailboxRevisions]);

  const sendingAccount = accounts?.find((account) => account.id === accountId);

  // Esc, overlay click, the X, and Cancel all land here - a dirty draft asks
  // for confirmation instead of being silently thrown away.
  function requestClose() {
    if (sendingRef.current) return;
    if (dirty) setConfirmDiscard(true);
    else closeCompose();
  }

  async function handleSend() {
    if (!compose.sourceMessageId || !editor || sendResult?.sent || sendingRef.current) return;
    const primary = collectRecipients(to);
    const copies = collectRecipients(cc);
    const blindCopies = collectRecipients(bcc);
    if ([primary, copies, blindCopies].some(({ invalid }) => invalid.length > 0)) {
      setSendError("Correct the invalid email addresses before sending.");
      return;
    }
    if (!primary.valid.length) {
      setSendError("Add at least one recipient in To.");
      return;
    }
    if (!sendingAccount) {
      setSendError("Select a sending account.");
      return;
    }

    setSendError(null);
    setSendResult(null);
    sendingRef.current = true;
    setPending(true);
    editor.setEditable(false, false);
    try {
      const result = await sendMutation.mutateAsync({
        id: compose.sourceMessageId,
        accountId: sendingAccount.id,
        mailboxRevision: mailboxRevisions.get(sendingAccount.id) ?? sendingAccount.mailbox_revision,
        to: mergeRecipients([], primary.valid),
        cc: mergeRecipients([], copies.valid),
        bcc: mergeRecipients([], blindCopies.valid),
        subject,
        bodyHtml: editor.getHTML(),
      });
      if (useUiStore.getState().compose !== compose || sessionSignal.aborted) return;
      if (!result.sent) {
        setDirty(true);
        setSendResult(result);
      } else if (result.warning || result.rejected_recipients.length > 0) {
        setDirty(false);
        setSendResult(result);
      } else {
        closeCompose();
      }
    } catch (error) {
      if (useUiStore.getState().compose === compose && !sessionSignal.aborted) {
        setSendError(error instanceof ApiError ? error.message : "Message submission failed.");
      }
    } finally {
      sendMutation.reset();
      sendingRef.current = false;
      setPending(false);
      if (!editor.isDestroyed) editor.setEditable(true, false);
    }
  }

  const accepted = sendResult?.sent === true;

  return (
    <Dialog.Root open={compose.open} onOpenChange={(open) => !open && requestClose()}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-50 bg-black/40" />
        <Dialog.Content className="glass-panel fixed inset-x-0 top-0 z-50 mx-auto flex h-dvh w-full max-w-2xl flex-col overflow-hidden max-sm:rounded-none sm:top-1/2 sm:h-[min(85dvh,48rem)] sm:w-[calc(100%-2rem)] sm:-translate-y-1/2">
          <div className="glass-divider flex items-center justify-between border-b px-3 py-2 sm:px-5">
            <Dialog.Title className="font-medium">
              {accepted ? "Message accepted by server" : compose.mode === "forward" ? "Forward message" : "Reply"}
            </Dialog.Title>
            <Dialog.Description className="sr-only">
              Write and send a {compose.mode} of this message.
            </Dialog.Description>
            <Dialog.Close
              aria-label="Close composer"
              disabled={pending}
              className="grid size-10 place-items-center rounded text-gray-500 hover:text-gray-700 dark:text-gray-400 dark:hover:text-gray-200"
            >
              <XIcon />
            </Dialog.Close>
          </div>

          {pending && <p role="status" className="px-5 py-2 text-sm">Sending…</p>}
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
            <fieldset disabled={pending} className="min-h-0 min-w-0 flex-1 space-y-3 overflow-y-auto px-3 py-3 sm:px-5">
              <div className="grid gap-1">
                <label htmlFor="compose-from" className="text-sm font-medium">From</label>
                <select
                  id="compose-from"
                  value={accountId ?? ""}
                  onChange={(event) => {
                    setAccountId(Number(event.target.value));
                    setDirty(true);
                  }}
                  className="input w-full min-w-0"
                >
                  {!sendingAccount && <option value="">Select an account</option>}
                  {accounts?.map((account) => {
                    const address = account.smtp_username || account.imap_username;
                    return (
                      <option key={account.id} value={account.id}>
                        {address && address !== account.name ? `${account.name} (${address})` : account.name}
                      </option>
                    );
                  })}
                </select>
              </div>
              <RecipientField label="To" value={to} onChange={(value) => { setTo(value); setDirty(true); }} />
              <RecipientField label="Cc" value={cc} onChange={(value) => { setCc(value); setDirty(true); }} />
              <RecipientField label="Bcc" value={bcc} onChange={(value) => { setBcc(value); setDirty(true); }} />
              <div className="grid gap-1">
                <label htmlFor="compose-subject" className="text-sm font-medium">Subject</label>
                <input
                  id="compose-subject"
                  value={subject}
                  onChange={(event) => {
                    setSubject(event.target.value);
                    setDirty(true);
                  }}
                  className="input w-full"
                />
              </div>
              {editor && <ComposeToolbar editor={editor} />}
              <EditorContent editor={editor} className="input min-w-0 text-sm" />
            </fieldset>
          )}

          <div className="glass-divider mt-auto flex shrink-0 flex-wrap items-center justify-between gap-2 border-t px-3 py-2 sm:px-5">
            {sendError && <p role="alert" className="min-w-0 break-words text-sm text-red-600 dark:text-red-400">{sendError}</p>}
            <div className="ml-auto flex shrink-0 gap-2">
              <button onClick={requestClose} disabled={pending} className="glass-button min-h-10">
                {accepted ? "Close" : "Cancel"}
              </button>
              {!accepted && (
                <button onClick={handleSend} disabled={pending || !editor} className="glass-button-primary min-h-10">
                  {pending ? "Sending..." : "Send"}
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
