import { useState } from "react";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import Shell from "./components/Shell";
import { I18nProvider } from "./i18n/I18nContext";
import { DashboardProvider } from "./pages/dashboard/context";
import { DashboardLayout } from "./pages/dashboard/DashboardLayout";
import { OverviewView } from "./pages/dashboard/OverviewView";
import { VideosView } from "./pages/dashboard/VideosView";
import { QueueView } from "./pages/dashboard/QueueView";
import { ContactsView } from "./pages/dashboard/ContactsView";
import { ThumbsView } from "./pages/dashboard/ThumbsView";
import { DispatcherView } from "./pages/dashboard/DispatcherView";
import UploadPage from "./pages/UploadPage";
import WhatsAppPage from "./pages/WhatsAppPage";

export default function App() {
  // Retry off globally: a 401 (missing/wrong key) must not spam, and the
  // 5 s status polls are the recovery path once the server/key is fixed.
  const [queryClient] = useState(
    () =>
      new QueryClient({
        defaultOptions: { queries: { retry: false } },
      }),
  );

  return (
    <QueryClientProvider client={queryClient}>
      <I18nProvider>
        <BrowserRouter
          basename="/app"
          future={{ v7_startTransition: true, v7_relativeSplatPath: true }}
        >
          {/* DashboardProvider wraps the shell: sidebar counts/recent jobs
              and the top search read the same state as the six views. */}
          <DashboardProvider>
            <Routes>
              <Route element={<Shell />}>
                <Route index element={<Navigate to="dashboard" replace />} />
                <Route path="dashboard" element={<DashboardLayout />}>
                  <Route index element={<OverviewView />} />
                  <Route path="videos" element={<VideosView />} />
                  <Route path="queue" element={<QueueView />} />
                  <Route path="contacts" element={<ContactsView />} />
                  <Route path="thumbnails" element={<ThumbsView />} />
                  <Route path="dispatcher" element={<DispatcherView />} />
                  <Route path="*" element={<Navigate to=".." replace />} />
                </Route>
                <Route path="upload" element={<UploadPage />} />
                <Route path="whatsapp" element={<WhatsAppPage />} />
                <Route path="*" element={<Navigate to="dashboard" replace />} />
              </Route>
            </Routes>
          </DashboardProvider>
        </BrowserRouter>
      </I18nProvider>
    </QueryClientProvider>
  );
}
