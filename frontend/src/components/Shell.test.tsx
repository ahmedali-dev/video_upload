import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import Shell from "./Shell";
import { I18nProvider } from "../i18n/I18nContext";
import { DashboardProvider } from "../pages/dashboard/context";

function jsonResponse(body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  document.documentElement.lang = "en";
  document.documentElement.dir = "ltr";
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      if (url.endsWith("/health")) {
        return jsonResponse({
          status: "ok",
          free_bytes: 10 * 1024 * 1024 * 1024,
          auth_required: false,
          ffmpeg: true,
          catalogue: true,
          whatsapp: "connected",
        });
      }
      if (url.endsWith("/whatsapp/status")) {
        return jsonResponse({
          enabled: true,
          state: "connected",
          connected: true,
          account: "+966500000000",
        });
      }
      if (url.includes("/uploads?")) {
        return jsonResponse({
          items: [],
          total: 0,
          limit: 24,
          skip: 0,
          summary: { counts: {}, stored_bytes: 0 },
          whatsapp: "connected",
        });
      }
      if (url.includes("/whatsapp/queue?")) {
        return jsonResponse({
          counts: {},
          paused: false,
          user_paused: false,
          workers: 5,
          parallel_same_number: false,
          whatsapp: "connected",
          jobs: [],
        });
      }
      if (url.endsWith("/whatsapp/contacts")) {
        return jsonResponse({ contacts: [] });
      }
      return jsonResponse({});
    }),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function renderShell() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <I18nProvider>
        <MemoryRouter
          initialEntries={["/dashboard"]}
          future={{ v7_startTransition: true, v7_relativeSplatPath: true }}
        >
          <DashboardProvider>
          <Routes>
            <Route element={<Shell />}>
              <Route path="dashboard" element={<div>dashboard page</div>} />
              <Route path="upload" element={<div>upload page</div>} />
              <Route path="whatsapp" element={<div>whatsapp page</div>} />
            </Route>
          </Routes>
          </DashboardProvider>
        </MemoryRouter>
      </I18nProvider>
    </QueryClientProvider>,
  );
}

describe("Shell", () => {
  it("renders nav links and the connected WhatsApp pill", async () => {
    renderShell();

    expect(screen.getByText("Overview")).toBeTruthy();
    expect(screen.getByText("Upload")).toBeTruthy();
    expect(screen.getByText("Connect WhatsApp")).toBeTruthy();
    expect(screen.getByText("Videos")).toBeTruthy();
    // Queue/dispatcher/contacts appear once WhatsApp is known on.
    expect(await screen.findByText("WhatsApp queue")).toBeTruthy();

    // Pill (appbar) + sidebar foot card both show the connected state.
    const connected = await screen.findAllByText("WhatsApp connected");
    expect(connected.length).toBeGreaterThanOrEqual(1);

    // No key button/row when the server needs no key.
    expect(screen.queryByLabelText("API key")).toBeNull();
  });

  it("switches to Arabic RTL when the language button is clicked", async () => {
    renderShell();
    await screen.findAllByText("WhatsApp connected");

    fireEvent.click(screen.getByRole("button", { name: /Switch language/ }));

    expect(document.documentElement.dir).toBe("rtl");
    expect(document.documentElement.lang).toBe("ar");
    expect(await screen.findByText("نظرة عامة")).toBeTruthy();
    expect(screen.getByText("رفع")).toBeTruthy();
    expect(localStorage.getItem("vu-lang")).toBe("ar");
  });
});
