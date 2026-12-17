const session = new AbortController();
const logoutNotice = "inboxone:logout";

export const sessionSignal = session.signal;

export function endSession(signedOut = false) {
  if (session.signal.aborted) return;
  if (signedOut) {
    try {
      localStorage.setItem(logoutNotice, String(Date.now()));
    } catch {
      // The current tab can still sign out when storage is disabled.
    }
  }
  session.abort();
  window.location.replace("/login");
}

// The cookie is shared across tabs. Clear each open tab when one signs out.
window.addEventListener("storage", (event) => {
  if (event.key === logoutNotice) endSession();
});
window.addEventListener("pageshow", (event) => {
  if (event.persisted) window.location.reload();
});
