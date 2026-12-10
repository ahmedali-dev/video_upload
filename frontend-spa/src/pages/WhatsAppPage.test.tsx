import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import WhatsAppPage from "./WhatsAppPage";
import { I18nProvider } from "../i18n/I18nContext";

// Page-state rendering from fixture status payloads (phase e): waiting for
// scan (QR blob shown), connected (logout fires), disabled (off panel),
// and the FAILED-session error state (problem row + spinner, no crash).

let statusPayload: Record<string, unknown>;
let qrStatus: number;
let posts: string[];

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  localStorage.setItem("vu-lang", "en");
  posts = [];
  qrStatus = 200;
  statusPayload = {
    enabled: true,
    backend: "waha",
    state: "waiting_for_scan",
    connected: false,
    account: null,
    error: null,
  };
  // jsdom's createObjectURL rejects undici Blobs from the fetch mock;
  // stub just those two methods.
  Object.defineProperty(URL, "createObjectURL", {
    value: vi.fn(() => "blob:qr-code"),
    configurable: true,
  });
  Object.defineProperty(URL, "revokeObjectURL", {
    value: vi.fn(),
    configurable: true,
  });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      if (init?.method === "POST") {
        posts.push(url);
        if (url.endsWith("/whatsapp/connect")) {
          return jsonResponse(202, { status: "connecting" });
        }
        if (url.endsWith("/whatsapp/logout")) {
          return jsonResponse(200, { state: "logged_out" });
        }
      }
      if (url.endsWith("/health")) {
        return jsonResponse(200, { status: "ok", auth_required: false });
      }
      if (url.endsWith("/whatsapp/status")) {
        return jsonResponse(200, statusPayload);
      }
      if (url.endsWith("/whatsapp/qr")) {
        if (qrStatus !== 200) return jsonResponse(qrStatus, { detail: "no code" });
        return new Response(new Uint8Array([137, 80, 78, 71]), {
          status: 200,
          headers: { "Content-Type": "image/png" },
        });
      }
      return jsonResponse(404, { detail: "not found" });
    }),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function renderPage() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <I18nProvider>
        <MemoryRouter
          future={{ v7_startTransition: true, v7_relativeSplatPath: true }}
        >
          <WhatsAppPage />
        </MemoryRouter>
      </I18nProvider>
    </QueryClientProvider>,
  );
}

function panel(container: HTMLElement, id: string): HTMLElement {
  const el = container.querySelector<HTMLElement>(`#${id}`);
  if (!el) throw new Error(`#${id} missing`);
  return el;
}

describe("WhatsAppPage", () => {
  it("waiting for scan: QR blob renders, connect button posts", async () => {
    const { container } = renderPage();

    expect(await screen.findByText("Waiting for scan")).toBeTruthy();
    const img = panel(container, "qrImg") as HTMLImageElement;
    await waitFor(() => expect(img.getAttribute("src") ?? "").toMatch(/^blob:/));
    expect(img.hasAttribute("hidden")).toBe(false);
    expect(panel(container, "qrPanel").hasAttribute("hidden")).toBe(false);
    expect(panel(container, "okPanel").hasAttribute("hidden")).toBe(true);
    expect(panel(container, "offPanel").hasAttribute("hidden")).toBe(true);
    expect(screen.getByText("Scan the code")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Start linking" }));
    await waitFor(() =>
      expect(posts.some((u) => u.endsWith("/whatsapp/connect"))).toBe(true),
    );
  });

  it("connected: ok panel shows, disconnect posts logout (no confirm)", async () => {
    statusPayload = {
      enabled: true,
      backend: "waha",
      state: "connected",
      connected: true,
      account: "…4567",
      error: null,
    };
    const { container } = renderPage();

    // findByText: the ok panel exists (hidden) before status lands, so
    // wait for the pill, which only reads Connected once data arrives.
    expect(await screen.findByText("Connected")).toBeTruthy();
    expect(screen.getByText("WhatsApp is connected")).toBeTruthy();
    expect(panel(container, "okPanel").hasAttribute("hidden")).toBe(false);
    expect(panel(container, "qrPanel").hasAttribute("hidden")).toBe(true);

    fireEvent.click(screen.getByRole("button", { name: "Disconnect" }));
    await waitFor(() =>
      expect(posts.some((u) => u.endsWith("/whatsapp/logout"))).toBe(true),
    );
  });

  it("disabled: off panel shows, QR panel hidden", async () => {
    statusPayload = { enabled: false, state: "disabled", connected: false };
    const { container } = renderPage();

    expect(await screen.findByText("WhatsApp is off")).toBeTruthy();
    expect(screen.getByText("Off")).toBeTruthy();
    expect(panel(container, "offPanel").hasAttribute("hidden")).toBe(false);
    expect(panel(container, "qrPanel").hasAttribute("hidden")).toBe(true);
    expect(panel(container, "okPanel").hasAttribute("hidden")).toBe(true);
  });

  it("FAILED session: error pill + problem row, spinner keeps waiting", async () => {
    statusPayload = {
      enabled: true,
      backend: "waha",
      state: "error",
      connected: false,
      account: null,
      error:
        "The WAHA session is FAILED. Look at the WAHA container's log or its dashboard (http://localhost:4000/dashboard)",
    };
    qrStatus = 404;
    const { container } = renderPage();

    expect(await screen.findByText("Error")).toBeTruthy();
    expect(screen.getByText(/WAHA session is FAILED/)).toBeTruthy();
    expect(panel(container, "qrPanel").hasAttribute("hidden")).toBe(false);
    const img = panel(container, "qrImg");
    await waitFor(() => expect(img.hasAttribute("hidden")).toBe(true));
    expect(panel(container, "qrSpin").hasAttribute("hidden")).toBe(false);
    expect(
      screen.getByText("If no code appears, press the link button to try again."),
    ).toBeTruthy();
  });
});
