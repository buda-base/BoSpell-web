// The New document page: typing never starts a check by itself; the button,
// Cmd/Ctrl+Enter or a paste of real Tibetan text does.
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent, waitFor, act } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

const uploadDocument = vi.fn();
const navigate = vi.fn();

vi.mock("../api/client", () => ({
  uploadDocument: (...a) => uploadDocument(...a),
  getPool: () => Promise.resolve([]),
  deleteDocument: () => Promise.resolve({ deleted: true }),
}));
vi.mock("react-router-dom", async (orig) => ({
  ...(await orig()),
  useNavigate: () => navigate,
}));
vi.mock("../components/Sidebar", () => ({ default: () => <nav /> }));

import NewDocument, { hasTibetan, pasteStartsCheck } from "../components/NewDocument.jsx";

const SENTENCE = "སངས་རྒྱས་ཀྱི་བསྟན་པ་རིན་པོ་ཆེ།";

function renderPage() {
  render(<MemoryRouter><NewDocument /></MemoryRouter>);
  return { box: screen.getByRole("textbox"), button: screen.getByRole("button", { name: "Check spelling" }) };
}

beforeEach(() => {
  uploadDocument.mockReset().mockResolvedValue({ id: 42 });
  navigate.mockReset();
});
afterEach(() => vi.useRealTimers());

describe("New document page", () => {
  it("typing, even a long pause after it, never starts a check", async () => {
    vi.useFakeTimers();
    const { box } = renderPage();
    fireEvent.change(box, { target: { value: "e" } });
    fireEvent.change(box, { target: { value: SENTENCE } });
    await act(async () => { vi.advanceTimersByTime(10000); });
    expect(uploadDocument).not.toHaveBeenCalled();
  });

  it("the button stays off until there is Tibetan text", () => {
    const { box, button } = renderPage();
    expect(button).toBeDisabled();
    fireEvent.change(box, { target: { value: "gj" } });
    expect(button).toBeDisabled();
    expect(screen.getByRole("status")).toHaveTextContent("BoSpell checks Tibetan text");
    fireEvent.change(box, { target: { value: SENTENCE } });
    expect(button).toBeEnabled();
    expect(screen.queryByText(/BoSpell checks Tibetan text/)).toBeNull();
  });

  it("Check spelling uploads the text and opens its review", async () => {
    const { box, button } = renderPage();
    fireEvent.change(box, { target: { value: SENTENCE } });
    fireEvent.click(button);
    await waitFor(() => expect(navigate).toHaveBeenCalledWith("/review?doc=42"));
    expect(uploadDocument).toHaveBeenCalledTimes(1);
  });

  it("Cmd/Ctrl+Enter checks too", async () => {
    const { box } = renderPage();
    fireEvent.change(box, { target: { value: SENTENCE } });
    fireEvent.keyDown(box, { key: "Enter", metaKey: true });
    await waitFor(() => expect(uploadDocument).toHaveBeenCalledTimes(1));
  });

  it("pasting a Tibetan passage checks straight away", async () => {
    const { box } = renderPage();
    fireEvent.paste(box, { clipboardData: { getData: () => SENTENCE } });
    fireEvent.change(box, { target: { value: SENTENCE } });
    await waitFor(() => expect(uploadDocument).toHaveBeenCalledTimes(1));
  });

  it("pasting a stray word or Latin text does not", async () => {
    const { box } = renderPage();
    fireEvent.paste(box, { clipboardData: { getData: () => "hello world, not Tibetan" } });
    fireEvent.change(box, { target: { value: "hello world, not Tibetan" } });
    fireEvent.paste(box, { clipboardData: { getData: () => "ཀ་ཁ" } });
    fireEvent.change(box, { target: { value: "hello world, not Tibetanཀ་ཁ" } });
    await new Promise((r) => setTimeout(r, 50));
    expect(uploadDocument).not.toHaveBeenCalled();
  });

  it("hasTibetan and pasteStartsCheck", () => {
    expect(hasTibetan("gj")).toBe(false);
    expect(hasTibetan("ཀ")).toBe(true);
    expect(pasteStartsCheck(SENTENCE)).toBe(true);
    expect(pasteStartsCheck("ཀ་ཁ")).toBe(false);
    expect(pasteStartsCheck("a long latin paragraph here")).toBe(false);
  });
});
