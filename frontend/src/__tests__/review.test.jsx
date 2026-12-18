// The review screen lists the syllables the model changed. The API client is
// mocked; the screen is rendered inside a MemoryRouter at /review?doc=1.
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ReviewScreen, {
  syllableChanges, segmentPieces, decorateRuns, buildProvenance,
  attributeChanges, normLabel, suggestionFeedback, stepOf, appliedChanges, effectiveDecisions, reviewChanges, STEPS,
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

  it("a line break turned into a space is not glued onto the next word's change", () => {
    const changes = syllableChanges("པར་ཤོག\nཀུནའ་ལོ།", "པར་ཤོག ཀུན་དགའ་ལོ།");
    expect(changes.map((c) => [c.original, c.suggestion])).toEqual([["ཀུནའ་", "ཀུན་དགའ་"]]);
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
    expect(prov.map((p) => p.step)).toEqual(["byt5", "byt5"]);
  });

  it("records which pipeline step proposed each decided change", () => {
    const rec = {
      step: "particles", replacement_type: "particle", status: "applied",
      source: "ཀ", target: "ཀྱ", start: 0, end: 2, entry: {},
    };
    const changes = attributeChanges(syllableChanges("ཀ་ཁ་", "ཀྱ་ཁྱ་"), [rec]);
    const decisions = { [changes[0].origStart]: "accept", [changes[1].origStart]: "accept" };
    const prov = buildProvenance("ཀ་ཁ་", changes, decisions, []);
    expect(prov.map((p) => p.step)).toEqual(["particles", "byt5"]);
  });

  it("tags a human edit on a span the model never flagged", () => {
    // No model changes; the human fixes ཁ་ themselves.
    const manuals = [{ origStart: 2, origEnd: 4, text: "ཁྱ་" }];
    const prov = buildProvenance("ཀ་ཁ་", [], {}, manuals);
    expect(prov).toEqual([{
      char_start: 2, char_end: 4, original: "ཁ་",
      model_suggestion: null, final: "ཁྱ་", decision: "human_fixed_missed", step: null,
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

  it("marks the plain syllables under a located suggestion so the screen can underline them", () => {
    const original = "ཉེ་ཞར་བབག";
    const sug = { key: "variants:1", orig_start: 3, orig_end: 6, source: "ཞར", target: "ཞོར",
      replacement: "ཞོར་", replacement_type: "variant-spelling", entry: {} };
    const pieces = segmentPieces(original, [], {}, [], [sug]);
    expect(pieces.filter((p) => p.hint).map((p) => p.text)).toEqual(["ཞར་"]);
    expect(pieces.filter((p) => !p.hint && p.text.trim()).length).toBe(2);
  });

  it("drops the underline once the word has been edited", () => {
    const sug = { key: "variants:1", orig_start: 3, orig_end: 6, source: "ཞར", target: "ཞོར", replacement: "ཞོར་" };
    const pieces = segmentPieces("ཉེ་ཞར་བབག", [], {}, [{ origStart: 3, origEnd: 6, text: "ཞོར་" }], [sug]);
    expect(pieces.filter((p) => p.hint)).toEqual([]);
    expect(pieces.map((p) => p.text)).toEqual(["ཉེ་", "ཞོར་", "བབག"]);
  });

  it("shows a hand edit over several syllables as one piece", () => {
    const original = "ག་ཀ་ཆ་ང";
    const pieces = segmentPieces(original, [], {}, [{ origStart: 2, origEnd: 6, text: "ཀ་ཅ་" }], []);
    expect(pieces.map((p) => p.text)).toEqual(["ག་", "ཀ་ཅ་", "ང"]);
  });

  it("works out accepted / typed_other and leaves untouched suggestions out", () => {
    const sg = (key, text) => ({ key, orig_start: 3, orig_end: 7, replacement: text });
    const seg1 = { original_text: "ཉེ་ཞར་བབག", suggestions: [sg("variants:1", "ཞོར་"), sg("archaic:1", "ཞར་པ་")] };
    expect(suggestionFeedback(seg1, seg1.original_text, [])).toEqual([]);
    expect(suggestionFeedback(seg1, seg1.original_text, [{ origStart: 3, origEnd: 7, text: "ཞོར་" }]))
      .toEqual([{ key: "variants:1", outcome: "accepted" }]);      // the sibling is just not chosen
    expect(suggestionFeedback(seg1, seg1.original_text, [{ origStart: 3, origEnd: 7, text: "ཞིར་" }]))
      .toEqual([{ key: "variants:1", outcome: "typed_other" }, { key: "archaic:1", outcome: "typed_other" }]);
    expect(suggestionFeedback(seg1, "something else", [{ origStart: 3, origEnd: 7, text: "x" }])).toBeUndefined();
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
          suggestions: [{
            key: "variants:1", step: "variants", replacement_type: "variant-spelling",
            source: "ཞར", target: "ཞོར", entry: { lexicon: "v.tsv", row: 1033 },
            orig_start: 3, orig_end: 7, word: "ཞར་", replacement: "ཞོར་",
          }],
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
    // Each step has its own colour class.
    expect(bo[0].classList.contains("step-archaic")).toBe(true);
    expect(model[0].classList.contains("step-byt5")).toBe(true);
    expect(hint.classList.contains("step-variants")).toBe(true);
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

  it("shows no BoOrtho marks when there are none, and greys out those steps' chips", async () => {
    segmentsData.segments = [seg({ id: 1 })];
    const { container } = renderScreen();
    await screen.findByText("Test doc");
    expect(container.querySelector(".via-boortho")).toBeNull();
    expect(container.querySelector(".syl-hint")).toBeNull();
    const chip = (label) => screen.getByRole("button", { name: new RegExp(label) });
    expect(chip("byT5 model")).toBeEnabled();
    for (const label of ["Abbreviation", "Standard spelling", "Archaic", "Particles"]) {
      expect(chip(label)).toBeDisabled();
    }
  });
});

describe("step filter (an off step is not applied)", () => {
  const chip = (label) => screen.getByRole("button", { name: new RegExp(`^${label}`) });
  beforeEach(() => {
    segmentsData = {
      document: { id: 1, title: "Test doc", status: "ready" },
      segments: [
        seg({
          id: 1, index: 0,
          original_text: "ཀོར་ཙེ་ཡིང་ཀྱིས།", tispell_output: "ཀོར་ཚེ་ཡིད་ཀྱིས།",
          norm_changes: [{
            step: "archaic", replacement_type: "archaic", status: "applied",
            source: "ཙེ", target: "ཚེ", start: 4, end: 6, entry: { lexicon: "archaic.tsv", row: 2 },
          }],
        }),
        seg({
          id: 2, index: 1, original_text: "ཉེ་ཞར་བབག།", tispell_output: "ཉེ་ཞར་བབག།",
          suggestions: [{
            key: "variants:1", step: "variants", replacement_type: "variant-spelling",
            source: "ཞར", target: "ཞོར", entry: {}, orig_start: 3, orig_end: 6,
            word: "ཞར་", replacement: "ཞོར་",
          }],
        }),
      ],
    };
  });

  it("has one chip per step with its count, all on at first", async () => {
    renderScreen();
    await screen.findByText("Test doc");
    expect(STEPS.map((st) => st.key)).toEqual(["abbreviation", "variants", "byt5", "archaic", "particles"]);
    expect(chip("Archaic")).toHaveAttribute("aria-pressed", "true");
    expect(chip("Archaic").textContent).toContain("1");
    expect(chip("Standard spelling").textContent).toContain("1");      // the suggestion counts
    expect(chip("byT5 model").textContent).toContain("1");
    expect(chip("Abbreviation")).toBeDisabled();
  });

  it("turning a step off puts the original text back, and on again re-applies it", async () => {
    const { container } = renderScreen();
    await screen.findByText("Test doc");
    const archaic = () => container.querySelector(".syl-change.step-archaic");
    const model = () => container.querySelector(".syl-change.step-byt5");
    const firstSeg = () => container.querySelector(".seg").textContent;
    expect(archaic().textContent).toBe("ཚེ་");

    fireEvent.click(chip("Archaic"));
    expect(chip("Archaic")).toHaveAttribute("aria-pressed", "false");
    expect(archaic()).toBeNull();                                  // no longer a change
    expect(firstSeg()).toContain("ཙེ་");                            // original text is back
    expect(model()).toBeTruthy();                                  // the others stay

    fireEvent.click(chip("Archaic"));
    expect(archaic().textContent).toBe("ཚེ་");
  });

  it("hides a suggestion's underline with its step", async () => {
    const { container } = renderScreen();
    await screen.findByText("Test doc");
    expect(container.querySelector(".syl-hint")).toBeTruthy();
    fireEvent.click(chip("Standard spelling"));
    expect(container.querySelector(".syl-hint")).toBeNull();
    fireEvent.click(chip("Standard spelling"));
    expect(container.querySelector(".syl-hint")).toBeTruthy();
  });

  it("an off step stays original when the segment is saved", async () => {
    const { container } = renderScreen();
    await screen.findByText("Test doc");
    fireEvent.click(chip("Archaic"));
    expect(screen.getByText("0 of 1 decided")).toBeInTheDocument();  // only byT5 in play
    fireEvent.mouseEnter(container.querySelector(".syl-change.step-byt5"));
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByText("Accept"));
    await waitFor(() => expect(submitReview).toHaveBeenCalled());
    // byT5's fix is in, archaic's is not.
    expect(submitReview.mock.calls[0][1].final_text).toBe("ཀོར་ཙེ་ཡིད་ཀྱིས།");
  });

  it("turning a step off undoes its accepted change on screen and in the saved text; on again brings it back", async () => {
    const { container } = renderScreen();
    await screen.findByText("Test doc");
    fireEvent.mouseEnter(container.querySelector(".syl-change.step-archaic"));
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByText("Accept"));
    await waitFor(() => expect(submitReview).toHaveBeenCalledTimes(1));
    expect(submitReview.mock.calls[0][1].final_text).toBe("ཀོར་ཚེ་ཡིང་ཀྱིས།");

    fireEvent.click(chip("Archaic"));
    // Off: no green mark, the original syllable, not counted, and re-saved as the original.
    await waitFor(() => expect(submitReview).toHaveBeenCalledTimes(2));
    expect(container.querySelector(".syl-change.step-archaic")).toBeNull();
    expect(container.querySelector(".seg").textContent).toContain("ཙེ་");
    expect(submitReview.mock.calls[1][1].action).toBe("keep");   // keep = the original text
    expect(screen.getByText("0 of 1 decided")).toBeInTheDocument();

    fireEvent.click(chip("Archaic"));
    // On again: the earlier accept is remembered and saved again.
    await waitFor(() => expect(submitReview).toHaveBeenCalledTimes(3));
    expect(submitReview.mock.calls[2][1].final_text).toBe("ཀོར་ཚེ་ཡིང་ཀྱིས།");
    expect(container.querySelector(".syl-change.step-archaic").textContent).toBe("ཚེ་");
    expect(screen.getByText("1 of 2 decided")).toBeInTheDocument();
  });

  it("accepting while a step is off never applies that step's changes", async () => {
    const { container } = renderScreen();
    await screen.findByText("Test doc");
    fireEvent.click(chip("Archaic"));
    fireEvent.mouseEnter(container.querySelector(".syl-change"));   // the byT5 change
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByText("Accept"));
    await waitFor(() => expect(submitReview).toHaveBeenCalled());
    expect(submitReview.mock.calls.at(-1)[1].final_text).toBe("ཀོར་ཙེ་ཡིད་ཀྱིས།");
  });

  it("toggling a step writes nothing when no saved segment changes", async () => {
    renderScreen();
    await screen.findByText("Test doc");
    fireEvent.click(chip("Archaic"));
    fireEvent.click(chip("Archaic"));
    await new Promise((r) => setTimeout(r, 20));
    expect(submitReview).not.toHaveBeenCalled();
  });

  it("a hidden change takes no part in a joined run", () => {
    const pieces = [
      { kind: "open", text: "ཀ་", change: {}, hidden: false },
      { kind: "plain", text: " " },
      { kind: "open", text: "ཁ་", change: {}, hidden: true },
    ];
    const out = decorateRuns(pieces);
    expect(out.every((p) => !p.bridge && p.runPos === null)).toBe(true);
  });

  it("maps a change to its step", () => {
    expect(stepOf({ origin: "model" })).toBe("byt5");
    expect(stepOf({ origin: "boortho", norm: { step: "particles" } })).toBe("particles");
    expect(stepOf(undefined)).toBe("byt5");
  });

  it("an off step drops out, decided or not", () => {
    const model = { id: "1:0", origin: "model" };
    const part = { id: "1:4", origin: "boortho", norm: { step: "particles" } };
    const all = [model, part];
    expect(appliedChanges(all, new Set())).toBe(all);
    expect(appliedChanges(all, new Set(["byt5"]))).toEqual([part]);
    expect(appliedChanges(all, new Set(["byt5", "particles"]))).toEqual([]);
  });

  it("an accepted change from an off step does not shape the saved text", () => {
    const model = { origStart: 0, origin: "model" };
    const arch = { origStart: 4, origin: "boortho", norm: { step: "archaic" } };
    const local = { 0: "accept", 4: "accept" };
    expect(effectiveDecisions([model, arch], local, new Set())).toBe(local);
    expect(effectiveDecisions([model, arch], local, new Set(["archaic"]))).toEqual({ 0: "accept" });
    expect(effectiveDecisions([model, arch], { 4: "keep" }, new Set(["archaic"]))).toEqual({ 4: "keep" });
  });
});


describe("BoOrtho suggestions in the popup", () => {
  const ORIGINAL = "སེམས་ཅན་ཉེ་ཞར་བབག།";
  const sug = (key, type, target, replacement) => ({
    key, step: key.split(":")[0], replacement_type: type, source: "ཞར", target,
    entry: {}, orig_start: ORIGINAL.indexOf("ཞར"), orig_end: ORIGINAL.indexOf("ཞར") + 3,
    word: "ཞར་", replacement,
  });
  const clickWord = (container, text) => {
    const el = [...container.querySelectorAll(".book-text .syl")].find((b) => b.textContent === text);
    fireEvent.click(el);
    return screen.findByRole("dialog");
  };
  const load = (suggestions) => {
    segmentsData = {
      document: { id: 1, title: "Test doc", status: "ready" },
      segments: [seg({ id: 7, original_text: ORIGINAL, tispell_output: ORIGINAL, suggestions })],
    };
  };

  it("looks exactly as before when there is no suggestion", async () => {
    load([]);
    const { container } = renderScreen();
    await screen.findByText("Test doc");
    const dialog = await clickWord(container, "ཞར་");
    expect(dialog.querySelector(".popover-suggest")).toBeNull();
    expect(within(dialog).getByText("Or type the spelling you want.")).toBeInTheDocument();
    expect(dialog.querySelector("input")).toBeTruthy();
  });

  it("shows one suggestion as a button with its step name, above the typing box", async () => {
    load([sug("variants:1", "variant-spelling", "ཞོར", "ཞོར་")]);
    const { container } = renderScreen();
    await screen.findByText("Test doc");
    const dialog = await clickWord(container, "ཞར་");
    const buttons = dialog.querySelectorAll(".suggest-btn");
    expect(buttons).toHaveLength(1);
    expect(buttons[0].textContent).toContain("ཞོར");
    expect(buttons[0].textContent).toContain("variant-spelling");
    expect(dialog.querySelector("input")).toBeTruthy();              // typing stays
    const order = [...dialog.querySelectorAll(".suggest-btn, input")];
    expect(order[0]).toBe(buttons[0]);                               // above the box
  });

  it("shows both when there are two", async () => {
    load([sug("variants:1", "variant-spelling", "ཞོར", "ཞོར་"), sug("archaic:1", "archaic", "ཞར་པ", "ཞར་པ་")]);
    const { container } = renderScreen();
    await screen.findByText("Test doc");
    const dialog = await clickWord(container, "ཞར་");
    expect([...dialog.querySelectorAll(".suggest-btn")].map((b) => b.textContent))
      .toEqual(["ཞོརvariant-spelling", "ཞར་པarchaic"]);
  });

  it("offers nothing on a word that has no suggestion", async () => {
    load([sug("variants:1", "variant-spelling", "ཞོར", "ཞོར་")]);
    const { container } = renderScreen();
    await screen.findByText("Test doc");
    const dialog = await clickWord(container, "ཉེ་");
    expect(dialog.querySelector(".popover-suggest")).toBeNull();
  });

  it("uses the located offsets, not the record's step-local ones, and saves text + feedback", async () => {
    // The record says start 3 (offset in its own step input); the word really is later.
    const s = sug("variants:1", "variant-spelling", "ཞོར", "ཞོར་");
    s.step = "variants";
    load([s]);
    expect(s.orig_start).not.toBe(3);
    const { container } = renderScreen();
    await screen.findByText("Test doc");
    const dialog = await clickWord(container, "ཞར་");
    fireEvent.click(dialog.querySelector(".suggest-btn"));
    await waitFor(() => expect(submitReview).toHaveBeenCalled());
    const [segmentId, payload] = submitReview.mock.calls[0];
    expect(segmentId).toBe(7);
    expect(payload.action).toBe("edit");
    expect(payload.final_text).toBe("སེམས་ཅན་ཉེ་ཞོར་བབག།");          // the word, tsheg kept
    expect(payload.suggestion_feedback).toEqual([{ key: "variants:1", outcome: "accepted" }]);
    expect(payload.provenance).toEqual([expect.objectContaining({
      original: "ཞར་", final: "ཞོར་", decision: "human_fixed_missed" })]);
  });

  it("typing something else records typed_other", async () => {
    load([sug("variants:1", "variant-spelling", "ཞོར", "ཞོར་")]);
    const { container } = renderScreen();
    await screen.findByText("Test doc");
    const dialog = await clickWord(container, "ཞར་");
    fireEvent.change(dialog.querySelector("input"), { target: { value: "ཞིར་" } });
    fireEvent.click(within(dialog).getByText("Save edit"));
    await waitFor(() => expect(submitReview).toHaveBeenCalled());
    const payload = submitReview.mock.calls[0][1];
    expect(payload.final_text).toBe("སེམས་ཅན་ཉེ་ཞིར་བབག།");
    expect(payload.suggestion_feedback).toEqual([{ key: "variants:1", outcome: "typed_other" }]);
  });

  it("a multi-syllable suggestion replaces the whole run from any of its syllables", async () => {
    const text = "ག་ཀ་ཆ་ང།";
    segmentsData = {
      document: { id: 1, title: "Test doc", status: "ready" },
      segments: [seg({ id: 8, original_text: text, tispell_output: text, suggestions: [{
        key: "variants:1", step: "variants", replacement_type: "variant-spelling",
        source: "ཀ་ཆ", target: "ཀ་ཅ", entry: {}, orig_start: 2, orig_end: 6,
        word: "ཀ་ཆ་", replacement: "ཀ་ཅ་" }] })],
    };
    const { container } = renderScreen();
    await screen.findByText("Test doc");
    const dialog = await clickWord(container, "ཆ་");                 // the second syllable
    fireEvent.click(dialog.querySelector(".suggest-btn"));
    await waitFor(() => expect(submitReview).toHaveBeenCalled());
    expect(submitReview.mock.calls[0][1].final_text).toBe("ག་ཀ་ཅ་ང།");
  });
});


describe("the page keeps the uploaded file's own layout", () => {
  it("draws sentences back to back: same lines and blank lines as the file, no break per sentence", async () => {
    const pieces = ["ཀ་ཁ། ", "ག་ང།", "\nཅ་ཆ།\n", "\nཇ་ཉ།"];
    segmentsData = {
      document: { id: 1, title: "Test doc", status: "ready" },
      segments: pieces.map((t, i) => seg({ id: i + 1, index: i, original_text: t, tispell_output: t })),
    };
    const { container } = renderScreen();
    await screen.findByText("Test doc");
    expect(container.querySelector(".book-text").textContent).toBe(pieces.join(""));
  });
});


describe("an expansion that adds a syllable is one change", () => {
  const rec = { step: "abbreviation", status: "applied", source: "ཀེུན", target: "ཀུན་མཁྱེན",
    start: 10, end: 14, entry: 1, replacement_type: "abbreviation" };

  it("ཀེུན -> ཀུན་མཁྱེན before a particle is one blue change, not blue + byT5", () => {
    const changes = reviewChanges(
      "བསྒོམས་པས་ཀེུན་ཀྱི་མཁྱེན་པ།", "བསྒོམས་པས་ཀུན་མཁྱེན་ཀྱི་མཁྱེན་པ།", [rec]);
    expect(changes.map((c) => [stepOf(c), c.original, c.suggestion]))
      .toEqual([["abbreviation", "ཀེུན་ཀྱི་", "ཀུན་མཁྱེན་ཀྱི་"]]);
  });

  it("a real model change right after an abbreviation stays the model's", () => {
    const changes = reviewChanges("ཀེུན་བསྟན་བ།", "ཀུན་མཁྱེན་བསྟན་པ།",
      [{ ...rec, start: 0, end: 4 }]);
    expect(changes.map(stepOf)).toEqual(["abbreviation", "byt5"]);
  });
});


describe("header while the spell check is running or failed", () => {
  const unscored = (id) => seg({ id, index: id, tispell_output: null, model_version: null });

  it("says it is still checking, never 'No spelling issues found', mid-check", async () => {
    segmentsData = {
      document: { id: 1, title: "Test doc", status: "processing" },
      segments: [unscored(1), unscored(2)],
    };
    renderScreen();
    await screen.findByText("Test doc");
    expect(screen.getByText("Checking spelling… 0 of 2 sentences")).toBeInTheDocument();
    expect(screen.queryByText(/No spelling issues found/)).toBeNull();
  });

  it("results that arrive mid-check keep their BoOrtho colours (no reload needed)", async () => {
    segmentsData = {
      document: { id: 1, title: "Test doc", status: "processing" },
      segments: [{ ...unscored(1), original_text: "ཀེུན་ཡིན།" }],
    };
    const { container } = renderScreen();
    await screen.findByText("Test doc");
    segmentsData = {
      document: { id: 1, title: "Test doc", status: "ready" },
      segments: [seg({
        id: 1, index: 1, original_text: "ཀེུན་ཡིན།", tispell_output: "ཀུན་མཁྱེན་ཡིན།",
        norm_changes: [{ step: "abbreviation", replacement_type: "abbreviation", status: "applied",
          source: "ཀེུན", target: "ཀུན་མཁྱེན", start: 0, end: 4, entry: 1 }],
      })],
    };
    await waitFor(() => expect(container.querySelector(".syl-change.step-abbreviation")).not.toBeNull(),
      { timeout: 5000 });
    expect(container.querySelector(".syl-change.step-byt5")).toBeNull();
  }, 10000);

  it("while checking, asks only for sentences checked since its last look", async () => {
    segmentsData = {
      document: { id: 1, title: "Test doc", status: "processing" },
      cursor: "2026-12-18T10:00:00",
      segments: [unscored(1)],
    };
    renderScreen();
    await screen.findByText("Test doc");
    await waitFor(() => expect(getDocumentSegments).toHaveBeenCalledWith("1", "2026-12-18T10:00:00"),
      { timeout: 5000 });
  }, 10000);

  it("shows the abbreviation + variants pre-pass before the model reaches a sentence", async () => {
    segmentsData = {
      document: { id: 1, title: "Test doc", status: "processing" },
      segments: [{ ...unscored(1), original_text: "ཀེུན་ཡིན།" }],
    };
    const { container } = renderScreen();
    await screen.findByText("Test doc");
    segmentsData = {
      document: { id: 1, title: "Test doc", status: "processing" },
      segments: [seg({
        id: 1, index: 1, original_text: "ཀེུན་ཡིན།", tispell_output: "ཀུན་མཁྱེན་ཡིན།",
        model_version: null,
        norm_changes: [{ step: "abbreviation", replacement_type: "abbreviation", status: "applied",
          source: "ཀེུན", target: "ཀུན་མཁྱེན", start: 0, end: 4, entry: 1 }],
      })],
    };
    await waitFor(() => expect(container.querySelector(".syl-change.step-abbreviation")).not.toBeNull(),
      { timeout: 5000 });
  }, 10000);

  it("says the check failed instead of 'No spelling issues found'", async () => {
    segmentsData = {
      document: { id: 1, title: "Test doc", status: "failed" },
      segments: [unscored(1)],
    };
    renderScreen();
    await screen.findByText("Test doc");
    expect(screen.getByText("Spell check failed")).toBeInTheDocument();
    expect(screen.queryByText(/No spelling issues found/)).toBeNull();
  });

  it("still says 'No spelling issues found' once a finished check found none", async () => {
    segmentsData = {
      document: { id: 1, title: "Test doc", status: "ready" },
      segments: [seg({ id: 1, original_text: "ག་ག།", tispell_output: "ག་ག།" })],
    };
    renderScreen();
    await screen.findByText("Test doc");
    expect(screen.getByText("No spelling issues found")).toBeInTheDocument();
  });
});


describe("back-to-back errors are one change", () => {
  const archaic = {
    step: "archaic", replacement_type: "archaic", status: "applied",
    source: "ཙེ", target: "ཚེ", start: 4, end: 6, entry: {},
  };

  it("merges two adjacent model fixes into one change", () => {
    const changes = reviewChanges("སགའ་ཞེའ་བྱ།", "དགའ་ཞེས་བྱ།", []);
    expect(changes.map((c) => [c.original, c.suggestion])).toEqual([["སགའ་ཞེའ་", "དགའ་ཞེས་"]]);
    expect(changes[0].parts).toHaveLength(2);
  });

  it("keeps changes from different steps apart", () => {
    const changes = reviewChanges("ཀོར་ཙེ་ཡིང་།", "ཀོར་ཚེ་ཡིད་།", [archaic]);
    expect(changes.map((c) => [c.original, stepOf(c)])).toEqual([["ཙེ་", "archaic"], ["ཡིང་", "byt5"]]);
  });

  it("keeps changes on either side of a shad apart", () => {
    const changes = reviewChanges("སགའ།ཞེའ་བྱ།", "དགའ།ཞེས་བྱ།", []);
    expect(changes).toHaveLength(2);
  });

  it("shows one popup and saves both fixes on one accept", async () => {
    segmentsData = {
      document: { id: 1, title: "Test doc", status: "ready" },
      segments: [seg({ id: 1, original_text: "སགའ་ཞེའ་བྱ།", tispell_output: "དགའ་ཞེས་བྱ།" })],
    };
    const { container } = renderScreen();
    await screen.findByText("Test doc");
    expect(container.querySelectorAll(".syl-change")).toHaveLength(1);
    expect(screen.getByText("0 of 1 decided")).toBeInTheDocument();
    fireEvent.mouseEnter(container.querySelector(".syl-change"));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("Change 1 of 1")).toBeInTheDocument();
    fireEvent.click(within(dialog).getByText("Accept"));
    await waitFor(() => expect(submitReview).toHaveBeenCalled());
    // Both fixes in = the whole suggestion, saved as a plain accept.
    expect(submitReview.mock.calls[0][1].action).toBe("accept");
    expect(screen.getByText("1 of 1 decided")).toBeInTheDocument();
  });

  it("reloads a saved review that accepted both parts as accepted", async () => {
    segmentsData = {
      document: { id: 1, title: "Test doc", status: "ready" },
      segments: [seg({
        id: 1, original_text: "སགའ་ཞེའ་བྱ།", tispell_output: "དགའ་ཞེས་བྱ།",
        my_review: { id: 5, action: "accept", final_text: "དགའ་ཞེས་བྱ།", model_version: "tibetan-byt5-v12b" },
      })],
    };
    renderScreen();
    await screen.findByText("Test doc");
    expect(screen.getByText("1 of 1 decided")).toBeInTheDocument();
  });

  it("reloads an older review that fixed only one part as an edit, keeping its text", async () => {
    segmentsData = {
      document: { id: 1, title: "Test doc", status: "ready" },
      segments: [seg({
        id: 1, original_text: "སགའ་ཞེའ་བྱ།", tispell_output: "དགའ་ཞེས་བྱ།",
        my_review: { id: 5, action: "edit", final_text: "དགའ་ཞེའ་བྱ།", model_version: "tibetan-byt5-v12b" },
      })],
    };
    const { container } = renderScreen();
    await screen.findByText("Test doc");
    expect(screen.getByText("1 of 1 decided")).toBeInTheDocument();
    expect(container.querySelector(".seg").textContent).toContain("དགའ་ཞེའ་");
  });
});
