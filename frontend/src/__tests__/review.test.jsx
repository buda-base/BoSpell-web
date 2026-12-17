// The review screen lists the syllables the model changed. The API client is
// mocked; the screen is rendered inside a MemoryRouter at /review?doc=1.
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ReviewScreen, {
  syllableChanges, segmentPieces, decorateRuns, buildProvenance,
  attributeChanges, normHints, normLabel,
} from "../components/ReviewScreen";

let segmentsData;
const getDocumentSegments = vi.fn();
const submitReview = vi.fn();
const clearReview = vi.fn();
const getRecombined = vi.fn();
const downloadText = vi.fn();
const downloadDocx = vi.fn();

vi.mock("../api/client", () => ({
  getDocumentSegments: (...a) => getDocumentSegments(...a),
  submitReview: (...a) => submitReview(...a),
  clearReview: (...a) => clearReview(...a),
  getRecombined: (...a) => getRecombined(...a),
  downloadText: (...a) => downloadText(...a),
  uploadDocument: () => Promise.resolve({ id: 1 }),
  getPool: () => Promise.resolve([]),
  deleteDocument: () => Promise.resolve({ deleted: true }),
}));

vi.mock("../api/docx", () => ({
  downloadDocx: (...a) => downloadDocx(...a),
}));

function seg(overrides = {}) {
  return {
    id: 1,
    index: 0,
    original_text: "སགའ་བྱ།",
    tispell_output: "དགའ་བྱ།",
    confidence: null,
    model_version: "tibetan-byt5-v12b",
    my_review: null,
    ...overrides,
  };
}

beforeEach(() => {
  segmentsData = {
    document: { id: 1, title: "Test doc", status: "ready" },
    segments: [
      seg({ id: 1, index: 0 }),
      seg({ id: 2, index: 1, original_text: "ག་ག།", tispell_output: "ག་ག།" }),
    ],
  };
  getDocumentSegments.mockReset().mockImplementation(() => Promise.resolve(segmentsData));
  submitReview.mockReset().mockImplementation((id, payload) =>
    Promise.resolve({
      id: 99,
      segment_id: id,
      action: payload.action === "keep" ? "reject" : payload.action,
      final_text: payload.final_text || payload.action === "accept" ? "དགའ་བྱ།" : "",
      flagged: false,
      flag_reason: null,
    })
  );
  clearReview.mockReset().mockResolvedValue({ cleared: true });
  getRecombined.mockReset().mockResolvedValue({ document_id: 1, title: "Test doc", text: "corrected" });
  downloadText.mockReset();
  downloadDocx.mockReset();
});

afterEach(() => vi.clearAllMocks());

function renderScreen() {
  return render(
    <MemoryRouter initialEntries={["/review?doc=1"]}>
      <ReviewScreen />
    </MemoryRouter>
  );
}

describe("syllableChanges", () => {
  it("widens a character edit out to the whole syllable", () => {
    const changes = syllableChanges("སགའ་ཞེའ་བྱ།", "དགའ་ཞེས་བྱ།");
    expect(changes.map((c) => [c.original, c.suggestion])).toEqual([
      ["སགའ་", "དགའ་"],
      ["ཞེའ་", "ཞེས་"],
    ]);
  });

  it("ignores a difference that is only spaces", () => {
    expect(syllableChanges("ཀ  ཁ།", "ཀ ཁ།")).toEqual([]);
  });
});

describe("decorateRuns (merging adjacent flagged syllables)", () => {
  it("tags two adjacent changes as one run (start + end)", () => {
    const changes = syllableChanges("ཀ་ཁ་ག་", "ཀྱ་ཁྱ་ག་");
    const pieces = decorateRuns(segmentPieces("ཀ་ཁ་ག་", changes, {}, []));
    const runs = pieces.filter((p) => p.kind !== "plain").map((p) => p.runPos);
    expect(runs).toEqual(["start", "end"]);
  });

  it("leaves a lone change un-merged (no run position)", () => {
    const changes = syllableChanges("ཀ་ཁ་", "ཀྱ་ཁ་");
    const pieces = decorateRuns(segmentPieces("ཀ་ཁ་", changes, {}, []));
    const changePieces = pieces.filter((p) => p.kind !== "plain");
    expect(changePieces).toHaveLength(1);
    expect(changePieces[0].runPos).toBeNull();
  });
});

describe("buildProvenance (per-label decision history)", () => {
  it("tags an accepted model fix and a kept overcorrection", () => {
    const changes = syllableChanges("ཀ་ཁ་ག་", "ཀྱ་ཁྱ་ག་"); // two model flags
    const decisions = { [changes[0].origStart]: "accept", [changes[1].origStart]: "keep" };
    const prov = buildProvenance("ཀ་ཁ་ག་", changes, decisions, []);
    expect(prov.map((p) => p.decision)).toEqual([
      "model_accepted", "model_overcorrected_kept",
    ]);
    expect(prov[0].model_suggestion).toBe(changes[0].suggestion);
  });

  it("tags a human edit on a span the model never flagged", () => {
    // No model changes; the human fixes ཁ་ themselves.
    const manuals = [{ origStart: 2, origEnd: 4, text: "ཁྱ་" }];
    const prov = buildProvenance("ཀ་ཁ་", [], {}, manuals);
    expect(prov).toEqual([{
      char_start: 2, char_end: 4, original: "ཁ་",
      model_suggestion: null, final: "ཁྱ་", decision: "human_fixed_missed",
    }]);
  });

  it("tags a human override of a model flag (answer differs from both)", () => {
    const changes = syllableChanges("ཀ་", "ཀྱ་"); // model flags ཀ -> ཀྱ
    const manuals = [{ origStart: changes[0].origStart, origEnd: changes[0].origEnd, text: "ཁ་" }];
    const prov = buildProvenance("ཀ་", changes, {}, manuals);
    expect(prov[0].decision).toBe("human_override");
    expect(prov[0].final).toBe("ཁ་");
  });

  it("skips undecided changes", () => {
    const changes = syllableChanges("ཀ་", "ཀྱ་");
    expect(buildProvenance("ཀ་", changes, {}, [])).toEqual([]);
  });
});

function openChange(container) {
  fireEvent.click(container.querySelector(".book-text .syl-change"));
  return screen.findByRole("dialog");
}

describe("ReviewScreen", () => {
  it("shows the corrected text, a counter, and no sentence stepper", async () => {
    const { container } = renderScreen();
    expect(await screen.findByText("Test doc")).toBeInTheDocument();
    expect(screen.getByText("0 of 1 decided")).toBeInTheDocument();
    expect(screen.queryByText(/Sentence/)).not.toBeInTheDocument();
    expect(container.querySelector(".book-text .syl-change.open").textContent).toBe("དགའ་");
    expect(container.querySelector(".margin-col")).toBeNull();
  });

  it("opens a popover on the text with the old and new syllable", async () => {
    const { container } = renderScreen();
    await screen.findByText("Test doc");
    const dialog = await openChange(container);
    expect(within(dialog).getByText("སགའ་")).toBeInTheDocument();
    expect(within(dialog).getByText("Change 1 of 1")).toBeInTheDocument();
    expect(dialog.querySelector("input")).toBeTruthy();
  });

  it("opens the popover just by hovering a changed syllable", async () => {
    const { container } = renderScreen();
    await screen.findByText("Test doc");
    fireEvent.mouseEnter(container.querySelector(".book-text .syl-change"));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByRole("button", { name: /^accept$/i })).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("button", { name: /^accept$/i }));
    await waitFor(() => expect(submitReview).toHaveBeenCalledWith(1, expect.objectContaining({ action: "accept" })));
  });

  it("accepts that syllable and saves the sentence", async () => {
    const { container } = renderScreen();
    await screen.findByText("Test doc");
    const dialog = await openChange(container);
    fireEvent.click(within(dialog).getByRole("button", { name: /^accept$/i }));
    await waitFor(() => expect(submitReview).toHaveBeenCalledWith(1, expect.objectContaining({ action: "accept" })));
    expect(await screen.findByText("1 of 1 decided")).toBeInTheDocument();
  });

  it("keeps the original syllable", async () => {
    const { container } = renderScreen();
    await screen.findByText("Test doc");
    const dialog = await openChange(container);
    fireEvent.click(within(dialog).getByRole("button", { name: /^keep$/i }));
    await waitFor(() => expect(submitReview).toHaveBeenCalledWith(1, expect.objectContaining({ action: "keep" })));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });

  it("decides with the A and K keys", async () => {
    const { container } = renderScreen();
    await screen.findByText("Test doc");
    await openChange(container);
    fireEvent.keyDown(window, { key: "a" });
    await waitFor(() => expect(submitReview).toHaveBeenCalledWith(1, expect.objectContaining({ action: "accept" })));
  });

  it("lets you change your mind after accepting", async () => {
    const { container } = renderScreen();
    await screen.findByText("Test doc");
    let dialog = await openChange(container);
    fireEvent.click(within(dialog).getByRole("button", { name: /^accept$/i }));
    await waitFor(() => expect(submitReview).toHaveBeenCalledWith(1, expect.objectContaining({ action: "accept" })));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    dialog = await openChange(container);
    fireEvent.click(within(dialog).getByRole("button", { name: /^keep$/i }));
    await waitFor(() => expect(submitReview).toHaveBeenLastCalledWith(1, expect.objectContaining({ action: "keep" })));
  });

  it("lets you edit a syllable the model changed", async () => {
    const { container } = renderScreen();
    await screen.findByText("Test doc");
    const dialog = await openChange(container);
    const field = within(dialog).getByRole("textbox");
    expect(field.value).toBe("དགའ་");
    fireEvent.change(field, { target: { value: "དགའི་" } });
    fireEvent.click(within(dialog).getByRole("button", { name: /save edit/i }));
    await waitFor(() =>
      expect(submitReview).toHaveBeenCalledWith(1, expect.objectContaining({
        action: "edit", final_text: "དགའི་བྱ།",
      }))
    );
    // The human typed an answer different from both the original and the model's
    // suggestion, so the provenance marks it an override of a model flag.
    const prov = submitReview.mock.calls.at(-1)[1].provenance;
    expect(prov.some((e) => e.decision === "human_override")).toBe(true);
  });

  it("lets you edit a syllable the model left unchanged", async () => {
    renderScreen();
    fireEvent.click(await screen.findByRole("button", { name: "བྱ།" }));
    const field = await screen.findByRole("textbox");
    fireEvent.change(field, { target: { value: "བྱས།" } });
    fireEvent.click(screen.getByRole("button", { name: /save edit/i }));
    await waitFor(() =>
      expect(submitReview).toHaveBeenCalledWith(1, expect.objectContaining({
        action: "edit", final_text: "སགའ་བྱས།",
      }))
    );
    // The model never flagged this syllable, so it's a human-caught miss.
    const prov = submitReview.mock.calls.at(-1)[1].provenance;
    expect(prov.some((e) => e.decision === "human_fixed_missed")).toBe(true);
  });

  it("jumps to the next change with the Next button", async () => {
    renderScreen();
    await screen.findByText("Test doc");
    fireEvent.click(screen.getByRole("button", { name: /next/i }));
    expect(await screen.findByRole("dialog")).toBeInTheDocument();
  });

  it("goes back one change with Undo", async () => {
    const { container } = renderScreen();
    expect(await screen.findByRole("button", { name: /undo/i })).toBeDisabled();
    const dialog = await openChange(container);
    fireEvent.click(within(dialog).getByRole("button", { name: /^keep$/i }));
    await waitFor(() => expect(submitReview).toHaveBeenCalledWith(1, expect.objectContaining({ action: "keep" })));
    const undo = screen.getByRole("button", { name: /undo/i });
    await waitFor(() => expect(undo).not.toBeDisabled());
    fireEvent.click(undo);
    await waitFor(() => expect(clearReview).toHaveBeenCalledWith(1));
    expect(await screen.findByText("0 of 1 decided")).toBeInTheDocument();
  });

  it("keeps a saved edit of a syllable the model missed", async () => {
    segmentsData.segments[0].my_review = {
      id: 5,
      segment_id: 1,
      action: "edit",
      final_text: "ཁ་བྱ།",
      flagged: false,
      model_version: "tibetan-byt5-v12b",
    };
    renderScreen();
    expect((await screen.findAllByText("ཁ་")).length).toBeGreaterThan(0);
    expect(screen.queryByText("སགའ་")).not.toBeInTheDocument();
  });

  it("ignores a review made against an older model run", async () => {
    segmentsData.segments[0].my_review = {
      id: 6,
      segment_id: 1,
      action: "accept",
      final_text: "སགའ་བྱ།",
      flagged: false,
      model_version: "fake-0",
    };
    renderScreen();
    expect(await screen.findByText("0 of 1 decided")).toBeInTheDocument();
  });

  it("exports the corrected text", async () => {
    renderScreen();
    fireEvent.click(await screen.findByRole("button", { name: /corrected \.txt/i }));
    await waitFor(() => expect(getRecombined).toHaveBeenCalledWith("1"));
    await waitFor(() => expect(downloadText).toHaveBeenCalled());
  });

  it("exports the corrected document as docx", async () => {
    renderScreen();
    fireEvent.click(await screen.findByRole("button", { name: /corrected \.docx/i }));
    await waitFor(() => expect(getRecombined).toHaveBeenCalledWith("1"));
    await waitFor(() =>
      expect(downloadDocx).toHaveBeenCalledWith(expect.stringMatching(/\.docx$/), "corrected")
    );
  });
});


describe("BoOrtho changes are shown apart from the model's", () => {
  const archaic = {
    step: "archaic", replacement_type: "archaic", status: "applied",
    source: "ཙེ", target: "ཚེ", start: 4, end: 6, entry: { lexicon: "archaic.tsv", row: 2 },
  };
  const variant = {
    step: "variants", replacement_type: "variant-spelling", status: "suggested",
    source: "ཞར", target: "ཞོར", start: 4, end: 6, entry: { lexicon: "v.tsv", row: 1033 },
  };

  it("tags a change as BoOrtho when an applied record sits inside it, else model", () => {
    const changes = syllableChanges("ཀོར་ཙེ་ཡིང་།", "ཀོར་ཚེ་ཡིད་།");
    expect(changes).toHaveLength(2);
    const tagged = attributeChanges(changes, [archaic]);
    expect(tagged[0].origin).toBe("boortho");
    expect(tagged[0].norm).toBe(archaic);
    expect(tagged[1].origin).toBe("model");
  });

  it("still matches when the record covers more syllables than the highlight", () => {
    const rec = { ...archaic, source: "ཀོར་ཙེ", target: "ཀོར་ཚེ" };
    const tagged = attributeChanges(syllableChanges("ཀོར་ཙེ་ཡིང་།", "ཀོར་ཚེ་ཡིང་།"), [rec]);
    expect(tagged.map((c) => c.origin)).toEqual(["boortho"]);
    const merged = attributeChanges(
      syllableChanges("ཀུནོམས་ཤོག\nཀུནའ་", "ཀུན་འཇོམས་ཤོག་ཀུན་དགའ་"),
      [{ ...archaic, source: "ཀུནའ", target: "ཀུན་དགའ" }]);
    expect(merged.map((c) => c.origin)).toEqual(["model", "boortho"]);
  });

  it("treats every change as the model's when there are no BoOrtho records", () => {
    const tagged = attributeChanges(syllableChanges("ཡིང་།", "ཡིད་།"), undefined);
    expect(tagged.map((c) => c.origin)).toEqual(["model"]);
  });

  it("ignores suggested records for attribution (they were not applied)", () => {
    const tagged = attributeChanges(syllableChanges("ཞར་།", "ཞོར་།"), [variant]);
    expect(tagged[0].origin).toBe("model");
  });

  it("finds where a suggestion applies in the original, and skips spots already changed", () => {
    const original = "སེམས་ཅན་ཉེ་ཞར་བབག";
    const hints = normHints(original, [], [variant]);
    expect(hints).toHaveLength(1);
    expect(original.slice(hints[0].origStart, hints[0].origEnd)).toBe("ཞར");
    // The model already changed that syllable: no separate hint.
    const changes = syllableChanges(original, "སེམས་ཅན་ཉེ་ཞོར་བབག");
    expect(normHints(original, changes, [variant])).toEqual([]);
    // Applied records and unknown forms produce no hint.
    expect(normHints(original, [], [archaic])).toEqual([]);
    expect(normHints("ཀ་ཁ།", [], [variant])).toEqual([]);
  });

  it("marks the plain syllables under a suggestion so the screen can underline them", () => {
    const original = "ཉེ་ཞར་བབག";
    const hints = normHints(original, [], [variant]);
    const pieces = segmentPieces(original, [], {}, [], hints);
    const marked = pieces.filter((p) => p.hint).map((p) => p.text);
    expect(marked).toEqual(["ཞར་"]);
    expect(pieces.filter((p) => !p.hint && p.text.trim()).length).toBe(2);
  });

  it("labels records readably", () => {
    expect(normLabel(archaic)).toBe("archaic · lexicon row 2");
    expect(normLabel({ replacement_type: "particle", entry: { group: "genitive" } }))
      .toBe("particle · genitive");
    expect(normLabel(variant)).toBe("variant spelling · lexicon row 1033");
  });
});


describe("ReviewScreen with BoOrtho changes", () => {
  beforeEach(() => {
    segmentsData = {
      document: { id: 1, title: "Test doc", status: "ready" },
      segments: [
        seg({
          id: 1, index: 0,
          original_text: "ཀོར་ཙེ་ཡིང་ཀྱིས།",
          tispell_output: "ཀོར་ཚེ་ཡིད་ཀྱིས།",
          norm_changes: [{
            step: "archaic", replacement_type: "archaic", status: "applied",
            source: "ཙེ", target: "ཚེ", start: 4, end: 6,
            entry: { lexicon: "archaic.tsv", row: 2 },
          }],
        }),
        seg({
          id: 2, index: 1,
          original_text: "ཉེ་ཞར་བབག།", tispell_output: "ཉེ་ཞར་བབག།",
          norm_changes: [{
            step: "variants", replacement_type: "variant-spelling", status: "suggested",
            source: "ཞར", target: "ཞོར", start: 3, end: 5,
            entry: { lexicon: "v.tsv", row: 1033 },
          }],
        }),
      ],
    };
  });

  it("colours the BoOrtho change apart from the model's and underlines the suggestion", async () => {
    const { container } = renderScreen();
    await screen.findByText("Test doc");
    const changes = [...container.querySelectorAll(".book-text .syl-change")];
    const bo = changes.filter((el) => el.classList.contains("via-boortho"));
    const model = changes.filter((el) => !el.classList.contains("via-boortho"));
    expect(bo.map((el) => el.textContent)).toEqual(["ཚེ་"]);
    expect(bo[0].getAttribute("title")).toBe("BoOrtho · archaic · lexicon row 2");
    expect(model.map((el) => el.textContent)).toEqual(["ཡིད་"]);

    const hint = container.querySelector(".book-text .syl-hint");
    expect(hint.textContent).toBe("ཞར་");
    expect(hint.getAttribute("title")).toMatch(/BoOrtho suggests ཞར → ཞོར .*Not applied/);
    expect(container.querySelector(".review-legend")).toBeTruthy();
  });

  it("names BoOrtho in the popover of its change, not of the model's", async () => {
    const { container } = renderScreen();
    await screen.findByText("Test doc");
    const [boEl, modelEl] = [
      container.querySelector(".book-text .via-boortho"),
      container.querySelector(".book-text .syl-change:not(.via-boortho)"),
    ];
    fireEvent.mouseEnter(boEl);
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("BoOrtho · archaic · lexicon row 2")).toBeInTheDocument();
    fireEvent.mouseLeave(boEl);
    fireEvent.click(modelEl);
    await waitFor(() => expect(screen.queryByText(/^BoOrtho · /)).not.toBeInTheDocument());
  });

  it("shows no legend or BoOrtho marks when there are none", async () => {
    segmentsData.segments = [seg({ id: 1 })];
    const { container } = renderScreen();
    await screen.findByText("Test doc");
    expect(container.querySelector(".review-legend")).toBeNull();
    expect(container.querySelector(".via-boortho")).toBeNull();
    expect(container.querySelector(".syl-hint")).toBeNull();
  });
});
