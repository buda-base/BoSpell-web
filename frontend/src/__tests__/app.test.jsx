// Tests for the TiSpell homepage (TICKET 10) plus the auth-gate routing it
// inherits from the skeleton (TICKET 08). The API client is mocked so no
// backend is needed.
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "../App";

// Mutable mock state the tests set before rendering.
let meResult;
let devEmail;
let poolDocs;
const claimDocument = vi.fn();
const releaseDocument = vi.fn();
const deleteDocument = vi.fn();
const resetDocument = vi.fn();

vi.mock("../api/client", () => ({
  getMe: () => Promise.resolve(meResult),
  getDevEmail: () => devEmail,
  setDevEmail: (e) => { devEmail = e; },
  loginUrl: () => "/login",
  logoutUrl: () => "/logout",
  getPool: () => Promise.resolve(poolDocs),
  claimDocument: (...args) => claimDocument(...args),
  releaseDocument: (...args) => releaseDocument(...args),
  deleteDocument: (...args) => deleteDocument(...args),
  resetDocument: (...args) => resetDocument(...args),
  getRecombined: () => Promise.resolve({ text: "" }),
  downloadText: () => {},
  uploadDocument: () => Promise.resolve({ id: 1 }),
  // The editor mounts after a claim/upload now, so its loader must resolve.
  getDocumentSegments: () => Promise.resolve({ document: { id: 1, title: "", status: "ready" }, segments: [] }),
  submitReview: () => Promise.resolve({}),
  clearReview: () => Promise.resolve({}),
}));

function doc(overrides = {}) {
  return {
    id: 1,
    title: "Untitled",
    status: "ready",
    total_segments: 10,
    reviewed_segments: 0,
    available: true,
    claimed: false,
    claimed_by_me: false,
    claimed_by: null,
    claimed_at: null,
    ...overrides,
  };
}

const annotator = {
  ok: true,
  user: {
    id: 1,
    email: "sonam.dolma@example.com",
    role: "annotator",
    is_admin: false,
    reliability_score: 0,
    auth0_enabled: false,
  },
};

beforeEach(() => {
  window.history.pushState({}, "", "/");
  poolDocs = [];
  claimDocument.mockReset().mockResolvedValue({ document_id: 1, claimed_by_me: true });
  releaseDocument.mockReset().mockResolvedValue({ document_id: 1, released: true });
  resetDocument.mockReset().mockResolvedValue({ id: 1, reset: true });
  deleteDocument.mockReset().mockResolvedValue({ id: 1, deleted: true });
});
afterEach(() => {
  vi.clearAllMocks();
});

describe("TiSpell homepage", () => {
  it("shows the signed-in user and the New document / Upload actions", async () => {
    devEmail = annotator.user.email;
    meResult = annotator;

    render(<App />);

    // The account card shows the display name (derived from the email), not the
    // full address, with the address available on hover (title attribute).
    expect(await screen.findByText("Sonam Dolma")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /new document/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /upload/i })).toBeInTheDocument();
  });

  it("lists all the reviewer's documents in one list, with progress on started ones", async () => {
    devEmail = annotator.user.email;
    meResult = annotator;
    poolDocs = [
      doc({ id: 1, title: "Mani Kabum vol. 1", reviewed_segments: 4, total_segments: 10,
            available: false, claimed: true, claimed_by_me: true, claimed_at: "2026-12-09T10:00:00Z" }),
      doc({ id: 2, title: "Lamrim Chenmo", available: true, claimed: false }),
    ];

    render(<App />);

    const docs = (await screen.findByLabelText("my-documents"));
    expect(within(docs).getByText("Mani Kabum vol. 1")).toBeInTheDocument();
    expect(within(docs).getByText(/4 \/ 10 segments reviewed/)).toBeInTheDocument();
    expect(within(docs).getByText("Lamrim Chenmo")).toBeInTheDocument();
  });

  it("deletes a document after you confirm", async () => {
    devEmail = annotator.user.email;
    meResult = annotator;
    poolDocs = [doc({ id: 2, title: "Lamrim Chenmo" })];
    vi.spyOn(window, "confirm").mockReturnValue(true);

    render(<App />);

    const docs = await screen.findByLabelText("my-documents");
    fireEvent.click(within(docs).getByRole("button", { name: /^delete$/i }));
    await waitFor(() => expect(deleteDocument).toHaveBeenCalledWith(2));
  });

  it("keeps a released document in progress and lets you start over", async () => {
    devEmail = annotator.user.email;
    meResult = annotator;
    poolDocs = [doc({ id: 3, title: "Released doc", reviewed_segments: 4, total_segments: 10, claimed: false })];
    vi.spyOn(window, "confirm").mockReturnValue(true);

    render(<App />);

    const docs = await screen.findByLabelText("my-documents");
    expect(within(docs).getByText("Released doc")).toBeInTheDocument();
    fireEvent.click(within(docs).getByRole("button", { name: /start over/i }));
    await waitFor(() => expect(resetDocument).toHaveBeenCalledWith(3));
  });

  it("keeps a document when you decline the delete prompt", async () => {
    devEmail = annotator.user.email;
    meResult = annotator;
    poolDocs = [doc({ id: 2, title: "Lamrim Chenmo" })];
    vi.spyOn(window, "confirm").mockReturnValue(false);

    render(<App />);

    const docs = await screen.findByLabelText("my-documents");
    fireEvent.click(within(docs).getByRole("button", { name: /^delete$/i }));
    expect(deleteDocument).not.toHaveBeenCalled();
  });

  it("claims a document from the pool", async () => {
    devEmail = annotator.user.email;
    meResult = annotator;
    poolDocs = [doc({ id: 7, title: "Fresh doc", available: true, claimed: false })];

    render(<App />);

    const claimBtn = await screen.findByRole("button", { name: /start reviewing/i });
    fireEvent.click(claimBtn);

    await waitFor(() => expect(claimDocument).toHaveBeenCalledWith(7));
  });

  it("shows an empty pool message when nothing is available", async () => {
    devEmail = annotator.user.email;
    meResult = annotator;
    poolDocs = [];

    render(<App />);

    expect(await screen.findByText(/no documents yet/i)).toBeInTheDocument();
    // Export lives on each document (per-doc "Corrected" buttons), not as a
    // global sidebar export-all — so the sidebar has no export buttons.
    expect(screen.queryByRole("button", { name: /export as/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /json/i })).not.toBeInTheDocument();
  });

  it("accepts only text and Word files for upload", async () => {
    devEmail = annotator.user.email;
    meResult = annotator;

    render(<App />);

    await screen.findByRole("button", { name: /new document/i });
    const input = document.querySelector('input[type="file"]');
    expect(input.accept).toBe(".txt,.docx");
  });
});

describe("auth gate", () => {
  it("shows the public landing page (with the free checker) to an anonymous user, not the app", async () => {
    devEmail = null;
    meResult = {
      ok: true,
      user: { id: 1, email: "dev@local", role: "annotator", is_admin: false,
              reliability_score: 0, auth0_enabled: false },
    };

    render(<App />);

    // Anonymous "/" is the landing page: the free rule-based cleaner + a Sign in CTA.
    expect(await screen.findByLabelText("free-checker")).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: /sign in/i }).length).toBeGreaterThan(0);
    // The private app (My docs) must NOT be shown to an anonymous visitor.
    expect(screen.queryByLabelText("my-documents")).not.toBeInTheDocument();
  });

  it("shows the landing page to an anonymous user in Auth0 mode (401)", async () => {
    devEmail = null;
    meResult = { ok: false, status: 401 };

    render(<App />);

    expect(await screen.findByLabelText("free-checker")).toBeInTheDocument();
  });
});
