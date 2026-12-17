import { mailKeys } from "../api/mailKeys";
import { useEffect } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { endSession, sessionSignal } from "../api/session";
import { receiveActivity, refreshActivity } from "../store/activityStore";
import { subscribeToMailQueueRefresh } from "../store/mailQueue";
import { useLiveSync } from "../api/liveSync";
import { affectsMailQuery, type MailEvent } from "../api/mailEvents";
import { mailboxReplaced } from "../api/mailboxReplacement";
import type { Account } from "../api/types";

// Mounted once in the authenticated shell, including Settings and hidden pages.
export default function LiveUpdates() {
  const cache = useQueryClient();
  useEffect(() => {
    const clientId = globalThis.crypto?.randomUUID?.() ??
      `${Date.now()}-${Math.random().toString(36).slice(2)}`;
    let disposed = false;
    let invalidationTimer: number | undefined;
    let connectionTimer: number | undefined;
    let changes: MailEvent[] = [];
    let connectedOnce = false;
    let initialSnapshot = true;
    const invalidate = (event: MailEvent = { type: "snapshot" }) => {
      changes.push(event);
      if (invalidationTimer !== undefined) return;
      invalidationTimer = window.setTimeout(() => {
        const events = changes;
        changes = [];
        invalidationTimer = undefined;
        const accounts = cache.getQueryData<Account[]>(mailKeys.accounts) ?? [];
        const resets = events.filter((change) => change.reset);
        if (resets.length) {
          cache.removeQueries({ predicate: (query) => query.queryKey[0] === mailKeys.messages[0] &&
            query.queryKey[1] === "detail" && resets.some((change) =>
              (query.state.data as { folder_id?: number } | undefined)?.folder_id === change.folder_id) });
        }
        void cache.invalidateQueries({ predicate: (query) =>
          events.some((change) => !(query.queryKey[0] === mailKeys.jobs[0] && change.origin_query &&
            (query.state.data as { id?: string } | undefined)?.id === change.origin_query) &&
            affectsMailQuery(query.queryKey, change, accounts)) });
        void cache.invalidateQueries({ queryKey: mailKeys.accounts });
        void cache.invalidateQueries({ queryKey: ["connections"] });
      }, 250);
    };
    const accountRevisions = new Map(
      cache.getQueryData<Account[]>(mailKeys.accounts)?.map((account) => [account.id, account.mailbox_revision]),
    );
    // Refetched accounts also catch replacements while the stream was disconnected.
    const unsubscribeAccounts = cache.getQueryCache().subscribe((event) => {
      if (event.type !== "updated" || event.action.type !== "success" ||
        event.query.queryKey.length !== 1 || event.query.queryKey[0] !== mailKeys.accounts[0]) return;
      for (const account of event.query.state.data as Account[]) {
        const previous = accountRevisions.get(account.id);
        accountRevisions.set(account.id, account.mailbox_revision);
        if (previous !== undefined && account.mailbox_revision > previous) {
          mailboxReplaced(cache, account.id, account.mailbox_revision);
        }
      }
    });
    const unsubscribeQueueRefresh = subscribeToMailQueueRefresh(invalidate);
    const connectionsChanged = () => {
      if (connectionTimer !== undefined) return;
      connectionTimer = window.setTimeout(() => {
        connectionTimer = undefined;
        void cache.invalidateQueries({ queryKey: ["connections"] });
      }, 250);
    };
    const countsChanged = () => {
      void cache.invalidateQueries({ queryKey: mailKeys.accounts });
      connectionsChanged();
    };
    const presence = (refreshStatus = false) => {
      const visible = document.visibilityState === "visible";
      void api.post("/api/sync/presence", { client_id: clientId, visible }).catch(() => {});
      if (visible && refreshStatus) {
        void refreshActivity();
      }
    };
    const onVisibility = () => presence(true);
    const onPageHide = () => {
      void fetch("/api/sync/presence", { method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json" }, keepalive: true,
        body: JSON.stringify({ client_id: clientId, visible: false }) }).catch(() => {});
    };
    let stream: EventSource | undefined;
    let reconnectTimer: number | undefined;
    const closeStream = () => {
      stream?.close();
      window.clearTimeout(reconnectTimer);
    };
    sessionSignal.addEventListener("abort", closeStream, { once: true });
    const connect = () => {
      if (disposed) return;
      const connection = new EventSource("/api/sync/events");
      stream = connection;
      connection.addEventListener("session-ended", () => endSession());
      connection.onopen = () => {
        if (disposed) return;
        useLiveSync.setState({ connected: true });
        if (connectedOnce) invalidate();
        else countsChanged();
        connectedOnce = true;
      };
      connection.onmessage = (event) => {
        if (disposed) return;
        const data = JSON.parse(event.data);
        if (data.type === "activity" || data.type === "snapshot") receiveActivity(data.items ?? []);
        if (data.type === "settings" || data.type === "snapshot") {
          void cache.invalidateQueries({ queryKey: ["settings"] });
        }
        if (data.type === "mailbox_replaced") {
          mailboxReplaced(cache, data.account_id, data.revision);
        } else if (data.type === "snapshot" && initialSnapshot) {
          initialSnapshot = false;
          countsChanged();
        } else if (data.type === "snapshot" || data.type === "folder" ||
          data.type === "folders" || data.type === "counts") {
          invalidate(data);
        } else if (data.type !== "activity") {
          connectionsChanged();
        }
      };
      connection.onerror = () => {
        if (disposed) return;
        // Some HTTP failures permanently close EventSource. Own the retry timer
        // so both initial connection failures and interrupted streams recover.
        connection.close();
        useLiveSync.setState({ connected: false });
        receiveActivity([]);
        if (document.visibilityState === "visible") void refreshActivity();
        void api.get<{ authenticated: boolean }>("/api/auth/me").then(({ authenticated }) => {
          if (!authenticated && !disposed) endSession();
        }).catch(() => {});
        reconnectTimer = window.setTimeout(connect, 3_000);
      };
    };
    connect();
    presence(true);
    // The selected view loads on demand; the supervisor owns background refreshes.
    const lease = window.setInterval(() => {
      if (document.visibilityState === "visible") presence();
    }, 20_000);
    const fallback = window.setInterval(() => {
      if (!useLiveSync.getState().connected) invalidate();
    }, 60_000);
    const activityFallback = window.setInterval(() => {
      if (!useLiveSync.getState().connected && document.visibilityState === "visible") {
        void refreshActivity();
      }
    }, 2_000);
    document.addEventListener("visibilitychange", onVisibility);
    window.addEventListener("pagehide", onPageHide);
    window.addEventListener("pageshow", onVisibility);
    return () => {
      disposed = true;
      unsubscribeQueueRefresh();
      unsubscribeAccounts();
      sessionSignal.removeEventListener("abort", closeStream);
      closeStream();
      window.clearTimeout(invalidationTimer);
      window.clearTimeout(connectionTimer);
      useLiveSync.setState({ connected: false });
      window.clearInterval(lease);
      window.clearInterval(fallback);
      window.clearInterval(activityFallback);
      receiveActivity([]);
      document.removeEventListener("visibilitychange", onVisibility);
      window.removeEventListener("pagehide", onPageHide);
      window.removeEventListener("pageshow", onVisibility);
      onPageHide();
    };
  }, [cache]);
  return null;
}
