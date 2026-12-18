import * as Dialog from "@radix-ui/react-dialog";
import { lazy, Suspense, useEffect } from "react";
import { BrowserRouter, Link, Navigate, Route, Routes, Outlet, useNavigate } from "react-router-dom";

import { useAuth } from "./api/useAuth";
import { useLayoutStore } from "./store/layoutStore";
import NewMailWatcher from "./components/NewMailWatcher";
import StatusBar from "./components/StatusBar";
import LiveUpdates from "./components/LiveUpdates";
import TabUnreadIndicator from "./components/TabUnreadIndicator";
import Toaster from "./components/Toaster";
import InboxPage from "./pages/InboxPage";
import LoginPage from "./pages/LoginPage";
import { useMailQueueSession } from "./store/mailQueue";
import { navigationRef } from "./store/navigation";
import { useUiStore } from "./store/uiStore";

const ComposeModal = lazy(() => import("./components/ComposeModal")
  .catch(() => ({ default: ComposerUnavailable })));
const SettingsAccountsPage = lazy(() => import("./pages/SettingsAccountsPage")
  .catch(() => ({ default: SettingsUnavailable })));

function ComposerUnavailable() {
  const closeCompose = useUiStore((state) => state.closeCompose);
  return (
    <Dialog.Root open onOpenChange={closeCompose}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-50 bg-black/40" />
        <Dialog.Content className="glass-panel fixed top-1/2 left-1/2 z-50 w-[calc(100%-2rem)] max-w-sm -translate-x-1/2 -translate-y-1/2 p-5">
          <Dialog.Title className="font-semibold">Could not load the composer</Dialog.Title>
          <Dialog.Description className="my-3 text-sm">Reconnect and reload the page to try again.</Dialog.Description>
          <Dialog.Close className="glass-button">Close</Dialog.Close>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

function SettingsUnavailable() {
  return (
    <div className="space-y-3 p-5">
      <p role="alert">Could not load settings. Reconnect and reload the page to try again.</p>
      <Link to="/inbox" className="underline">Back to inbox</Link>
    </div>
  );
}

function Composer() {
  const compose = useUiStore((state) => state.compose);
  if (!compose.open) return null;
  return (
    <Suspense fallback={<p role="status" className="glass-panel fixed right-4 bottom-12 z-50 p-3 text-sm">Loading composer…</p>}>
      <ComposeModal compose={compose} />
    </Suspense>
  );
}

function RequireAuth({ isAuthenticated, isLoading }: { isAuthenticated: boolean; isLoading: boolean }) {
  const navigate = useNavigate();

  useEffect(() => {
    navigationRef.current = navigate;
  }, [navigate]);

  if (isLoading) return null;
  if (!isAuthenticated) return <Navigate to="/login" replace />;
  return (
    <>
      <div className="flex h-dvh flex-col">
        <main className="min-h-0 flex-1 overflow-y-auto"><Outlet /></main>
        <StatusBar />
        <LiveUpdates />
      </div>
      <Composer />
      <NewMailWatcher />
      <TabUnreadIndicator />
      <Toaster />
    </>
  );
}

export default function App() {
  const { isAuthenticated, isLoading } = useAuth();
  useMailQueueSession(isAuthenticated, isLoading);
  const density = useLayoutStore((s) => s.density);
  useEffect(() => { document.body.dataset.density = density; }, [density]);
  return (
    <BrowserRouter>
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route element={<RequireAuth isAuthenticated={isAuthenticated} isLoading={isLoading} />}>
          <Route path="/inbox" element={<InboxPage />} />
          <Route path="/settings/accounts" element={
            <Suspense fallback={<p role="status" className="p-5">Loading settings…</p>}>
              <SettingsAccountsPage />
            </Suspense>
          } />
        </Route>
        <Route path="*" element={<Navigate to="/inbox" replace />} />
      </Routes>
    </BrowserRouter>
  );
}
