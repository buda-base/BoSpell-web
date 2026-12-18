// Review is syllable by syllable. The model still runs per sentence on the
// server; this screen only asks about the syllables it changed, and lets you
// correct a syllable it left alone.
import { memo, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import {
  getDocumentSegments, setReadingFocus, submitReview, clearReview,
  getRecombined, downloadText,
} from "../api/client";
import { downloadDocx } from "../api/docx";
import Sidebar from "./Sidebar";
import { useSidebar, PanelToggle } from "../ui/sidebarState";

const BREAKS = new Set(["་", "།", "༔", "༎", " ", "\t", "\n"]);

function computeDiff(a, b) {
  if (a === b) return [{ type: "equal", text: a }];
  const n = a.length;
  const m = b.length;
  if (n * m > 250000) return [{ type: "del", text: a }, { type: "ins", text: b }];
  const dp = Array.from({ length: n + 1 }, () => new Int32Array(m + 1));
  for (let i = n - 1; i >= 0; i--) {
    for (let j = m - 1; j >= 0; j--) {
      dp[i][j] = a[i] === b[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
    }
  }
  const parts = [];
  const push = (type, ch) => {
    const last = parts[parts.length - 1];
    if (last && last.type === type) last.text += ch;
    else parts.push({ type, text: ch });
  };
  let i = 0;
  let j = 0;
  while (i < n && j < m) {
    if (a[i] === b[j]) { push("equal", a[i]); i++; j++; }
    else if (dp[i + 1][j] >= dp[i][j + 1]) { push("del", a[i]); i++; }
    else { push("ins", b[j]); j++; }
  }
  while (i < n) { push("del", a[i]); i++; }
  while (j < m) { push("ins", b[j]); j++; }
  return parts;
}

function widen(text, start, end) {
  let a = start;
  let b = end;
  while (a > 0 && !BREAKS.has(text[a - 1])) a -= 1;
  while (b < text.length && !BREAKS.has(text[b])) b += 1;
  if (b < text.length && (text[b] === "་" || text[b] === "།" || text[b] === "༔")) b += 1;
  return [a, b];
}

// One model edit, widened to the whole syllable (tsheg included).
export function syllableChanges(original, suggestion) {
  const a = String(original || "").replace(/\n+$/, "");
  const b = String(suggestion == null ? original : suggestion).replace(/\n+$/, "");
  if (a.replace(/\s+/g, "") === b.replace(/\s+/g, "")) return [];
  const parts = computeDiff(a, b);
  const raw = [];
  let origPos = 0;
  let sugPos = 0;
  let i = 0;
  while (i < parts.length) {
    if (parts[i].type === "equal") {
      origPos += parts[i].text.length;
      sugPos += parts[i].text.length;
      i += 1;
      continue;
    }
    const origStart = origPos;
    const sugStart = sugPos;
    let touched = "";
    while (i < parts.length && parts[i].type !== "equal") {
      if (parts[i].type !== "ins") origPos += parts[i].text.length;
      if (parts[i].type !== "del") sugPos += parts[i].text.length;
      touched += parts[i].text;
      i += 1;
    }
    // Only spaces or line breaks changed (the model turned a line break into a
    // space): that is layout, not spelling. It is not a change, and it must not
    // be widened into the syllables around it and glued onto a real change.
    if (!touched.trim()) continue;
    const [os, oe] = widen(a, origStart, origPos);
    const [ss, se] = widen(b, sugStart, sugPos);
    raw.push({ origStart: os, origEnd: oe, sugStart: ss, sugEnd: se });
  }
  raw.sort((x, y) => x.origStart - y.origStart);
  const merged = [];
  for (const ch of raw) {
    const prev = merged[merged.length - 1];
    if (prev && ch.origStart < prev.origEnd) {
      prev.origEnd = Math.max(prev.origEnd, ch.origEnd);
      prev.sugStart = Math.min(prev.sugStart, ch.sugStart);
      prev.sugEnd = Math.max(prev.sugEnd, ch.sugEnd);
    } else {
      merged.push({ ...ch });
    }
  }
  return merged
    .map((ch) => ({
      ...ch,
      original: a.slice(ch.origStart, ch.origEnd),
      suggestion: b.slice(ch.sugStart, ch.sugEnd),
    }))
    .filter((ch) => ch.original !== ch.suggestion && (ch.original.trim() || ch.suggestion.trim()));
}

function bodyOf(text) {
  return String(text || "").replace(/\n+$/, "");
}

// --- BoOrtho (rule-based) changes, shown apart from the model's ------------------
// `norm` is a segment's `norm_changes` from the API: one record per BoOrtho
// replacement (status "applied") or suggestion (status "suggested", NOT applied).

// The pipeline steps a highlight can come from, in pipeline order. "byt5" is the
// model; the rest are BoOrtho. Each has its own colour (see .step-* in the CSS).
export const STEPS = [
  { key: "abbreviation", label: "Abbreviation" },
  { key: "variants", label: "Standard spelling" },
  { key: "byt5", label: "byT5 model" },
  { key: "archaic", label: "Archaic" },
  { key: "particles", label: "Particles" },
];

// Which step made a change: its BoOrtho record's step, otherwise the model.
export function stepOf(change) {
  return change && change.origin === "boortho" && change.norm ? change.norm.step : "byt5";
}

// The changes in play, in document order: only those whose step is switched on
// in the filter. An off step is not applied at all, decided or not: its changes
// read as the original text, are not counted, and are saved and downloaded as
// the original. Decisions on them are remembered and come back with the step.
export function appliedChanges(changes, hiddenSteps) {
  if (!hiddenSteps || hiddenSteps.size === 0) return changes;
  return changes.filter((ch) => !hiddenSteps.has(stepOf(ch)));
}

// The decisions that actually shape the saved text of one segment: an accepted
// change from an off step is left out (its original text stays). Keep and hand
// edits are unaffected: keep already is the original, and a hand edit is the
// reviewer's own text, not the step's.
export function effectiveDecisions(segChanges, local, hiddenSteps) {
  if (!hiddenSteps || hiddenSteps.size === 0) return local;
  const out = { ...local };
  for (const ch of segChanges) {
    if (out[ch.origStart] === "accept" && hiddenSteps.has(stepOf(ch))) delete out[ch.origStart];
  }
  return out;
}

export function normLabel(rec) {
  if (!rec) return "";
  const kind = String(rec.replacement_type || "").replace(/-/g, " ");
  const where = rec.entry && rec.entry.group ? ` · ${rec.entry.group}`
    : rec.entry && rec.entry.row ? ` · lexicon row ${rec.entry.row}` : "";
  return kind + where;
}

// Tag each syllable change as coming from BoOrtho or the model. A change is
// BoOrtho's when an APPLIED record's source/target sit inside it.
export function attributeChanges(changes, norm) {
  const applied = (norm || []).filter((n) => n.status === "applied" && n.source);
  // A record can cover more syllables than the screen flags (the unchanged ones
  // are not highlighted), so compare without tsheg/shad and accept containment
  // either way round.
  const core = (t) => String(t || "").replace(/[་།༔\s]/g, "");
  const within = (a, b) => a !== "" && (a.includes(b) || b.includes(a));
  const tagged = changes.map((ch) => {
    const rec = applied.find((n) => within(core(ch.original), core(n.source))
      && (!n.target || within(core(ch.suggestion), core(n.target))));
    return rec ? { ...ch, origin: "boortho", norm: rec } : { ...ch, origin: "model" };
  });
  // An expansion that adds a syllable (ཀེུན -> ཀུན་མཁྱེན) can come out of the
  // diff as two changes: ཀེུན -> ཀུན, then the added མཁྱེན glued onto the next
  // syllable (ཀྱི -> མཁྱེན་ཀྱི), which no record matches and so looks like the
  // model's. When the two touch and only together contain the record's target,
  // they are one BoOrtho change.
  const out = [];
  for (const ch of [...tagged].sort((x, y) => x.origStart - y.origStart)) {
    const prev = out[out.length - 1];
    if (prev && prev.origin === "boortho" && ch.origin === "model"
        && prev.origEnd === ch.origStart && prev.sugEnd === ch.sugStart
        && prev.norm.target
        && !core(prev.suggestion).includes(core(prev.norm.target))
        && core(prev.suggestion + ch.suggestion).includes(core(prev.norm.target))) {
      out[out.length - 1] = {
        ...prev,
        origEnd: ch.origEnd,
        sugEnd: ch.sugEnd,
        original: prev.original + ch.original,
        suggestion: prev.suggestion + ch.suggestion,
      };
      continue;
    }
    out.push(ch);
  }
  return out;
}

// Back-to-back changes from the same step are one error to the reviewer: one
// highlight, one popup, one decision. "Back to back" means one syllable ends
// exactly where the next begins (no shad between, since a shad ends a clause).
// Changes from different steps stay apart so the step filter can still turn
// each step on or off. A merged change keeps its `parts` (the syllable-level
// changes it is made of) so a saved review can be matched back to it.
export function mergeAdjacent(changes, original, suggestion) {
  const a = bodyOf(original);
  const b = bodyOf(suggestion == null ? original : suggestion);
  const out = [];
  for (const ch of [...changes].sort((x, y) => x.origStart - y.origStart)) {
    const prev = out[out.length - 1];
    const backToBack = prev && ch.origStart === prev.origEnd && ch.sugStart === prev.sugEnd
      && !/[།༔]\s*$/.test(prev.original) && stepOf(prev) === stepOf(ch);
    if (!backToBack) {
      out.push({ ...ch, parts: [ch] });
      continue;
    }
    prev.origEnd = ch.origEnd;
    prev.sugEnd = ch.sugEnd;
    prev.original = a.slice(prev.origStart, prev.origEnd);
    prev.suggestion = b.slice(prev.sugStart, prev.sugEnd);
    prev.parts = [...prev.parts, ch];
  }
  return out;
}

// The changes the review screen works with for one segment: syllable-level
// edits, tagged with the step that made them, back-to-back ones merged.
export function reviewChanges(original, suggestion, norm) {
  return mergeAdjacent(attributeChanges(syllableChanges(original, suggestion), norm), original, suggestion);
}

// The changes of one segment, worked out once per segment version and text
// rather than on every render: a book has thousands of segments, and the
// screen re-renders on every hover. A segment object is replaced (never
// edited) when its data changes, so it is a safe cache key.
const changeCache = new WeakMap();
export function changesOf(seg, base) {
  const hit = changeCache.get(seg);
  if (hit && hit.base === base) return hit.changes;
  const changes = reviewChanges(base, seg.tispell_output, seg.norm_changes);
  changeCache.set(seg, { base, changes });
  return changes;
}

// What the reviewer did with BoOrtho's one-click suggestions on a segment,
// worked out from the hand edits they now have: a suggestion is "accepted" when
// an edit on its word(s) is exactly its replacement, "typed_other" when they
// typed something else there. Untouched suggestions are left out (= ignored).
export function suggestionFeedback(seg, base, manualList) {
  if (base !== seg.original_text) return undefined;
  const out = [];
  for (const sug of seg.suggestions || []) {
    const edit = (manualList || []).find((m) => m.origStart < sug.orig_end && m.origEnd > sug.orig_start);
    if (!edit) continue;
    const sameWord = (seg.suggestions || []).filter(
      (o) => o.orig_start === sug.orig_start && o.orig_end === sug.orig_end);
    if (edit.text === sug.replacement) out.push({ key: sug.key, outcome: "accepted" });
    else if (!sameWord.some((o) => o.replacement === edit.text)) out.push({ key: sug.key, outcome: "typed_other" });
  }
  return out;
}

function withNewline(original, body) {
  return original.endsWith("\n") ? `${body}\n` : body;
}

function splitPlain(text, baseStart) {
  const pieces = [];
  const re = /[^་།༔\s\n]+[་།༔]?|\s+|\n/g;
  let match;
  while ((match = re.exec(text))) {
    pieces.push({
      text: match[0],
      start: baseStart + match.index,
      end: baseStart + match.index + match[0].length,
    });
  }
  const covered = pieces.length ? pieces[pieces.length - 1].end - baseStart : 0;
  if (covered < text.length) {
    pieces.push({ text: text.slice(covered), start: baseStart + covered, end: baseStart + text.length });
  }
  return pieces;
}

// Model accepts and hand edits are stored against the original sentence, so
// applying one never shifts the others.
export function composeBody(original, changes, decisions, manuals) {
  const events = [];
  const handEdited = new Set((manuals || []).map((m) => m.origStart));
  for (const ch of changes) {
    if (decisions[ch.origStart] === "accept" && !handEdited.has(ch.origStart)) {
      events.push({ start: ch.origStart, end: ch.origEnd, text: ch.suggestion });
    }
  }
  for (const edit of manuals || []) {
    events.push({ start: edit.origStart, end: edit.origEnd, text: edit.text });
  }
  events.sort((a, b) => b.start - a.start);
  let body = bodyOf(original);
  for (const event of events) {
    body = body.slice(0, event.start) + event.text + body.slice(event.end);
  }
  return body;
}

// Per-label provenance for ONE segment: one entry per decided label, tagged with
// how it came to be. This is what lets the training export say "the human caught
// this, the model overcorrected that". `decisions` is keyed by origStart with
// "accept" | "keep" | "edit"; `manuals` is the list of free-typed edits.
//   model_accepted            model flagged it, human took the model's fix
//   model_overcorrected_kept  model flagged it, human kept the original
//   human_override            model flagged it, human typed a different answer
//   human_fixed_missed        model did NOT flag it, human corrected it anyway
// Each entry also records `step`: which pipeline step proposed the change
// ("abbreviation", "variants", "byt5", "archaic", "particles"), or null for a
// span only the human touched. "model_*" decisions cover every step's proposal.
export function buildProvenance(original, changes, decisions, manuals) {
  const base = bodyOf(original);
  const manualList = manuals || [];
  const manualAt = (start, end) =>
    manualList.find((m) => m.origStart === start && m.origEnd === end);
  const handled = new Set();
  const entries = [];

  for (const ch of changes) {
    const manual = manualAt(ch.origStart, ch.origEnd);
    let decision;
    let finalText;
    if (manual) {
      handled.add(manual);
      finalText = manual.text;
      if (manual.text === ch.suggestion) decision = "model_accepted";
      else if (manual.text === ch.original) decision = "model_overcorrected_kept";
      else decision = "human_override";
    } else {
      const choice = decisions[ch.origStart];
      if (choice === "accept") { decision = "model_accepted"; finalText = ch.suggestion; }
      else if (choice === "keep") { decision = "model_overcorrected_kept"; finalText = ch.original; }
      else continue; // not decided yet — no provenance
    }
    entries.push({
      char_start: ch.origStart,
      char_end: ch.origEnd,
      original: ch.original,
      model_suggestion: ch.suggestion,
      final: finalText,
      decision,
      step: stepOf(ch),
    });
  }

  for (const m of manualList) {
    if (handled.has(m)) continue; // already counted as an override/accept/keep
    const original_text = base.slice(m.origStart, m.origEnd);
    if (m.text === original_text) continue; // no real change
    entries.push({
      char_start: m.origStart,
      char_end: m.origEnd,
      original: original_text,
      model_suggestion: null, // the model never flagged this span
      final: m.text,
      decision: "human_fixed_missed",
      step: null,
    });
  }

  entries.sort((a, b) => a.char_start - b.char_start);
  return entries;
}

export function segmentPieces(original, changes, decisions, manuals, hints) {
  const body = bodyOf(original);
  const sorted = [...changes].sort((a, b) => a.origStart - b.origStart);
  const spans = [];
  let cursor = 0;
  for (const ch of sorted) {
    if (ch.origStart > cursor) spans.push({ kind: "plain", start: cursor, end: ch.origStart });
    const choice = decisions[ch.origStart];
    const hand = (manuals || []).find((m) => m.origStart === ch.origStart && m.origEnd === ch.origEnd);
    spans.push({
      kind: hand ? "edit" : choice || "open",
      start: ch.origStart,
      end: ch.origEnd,
      // The text reads as corrected. Only "keep" brings the original back.
      text: hand ? hand.text : choice === "keep" ? ch.original : ch.suggestion,
      change: ch,
    });
    cursor = ch.origEnd;
  }
  if (cursor < body.length || sorted.length === 0) spans.push({ kind: "plain", start: cursor, end: body.length });

  const pieces = [];
  for (const span of spans) {
    if (span.kind !== "plain") {
      pieces.push(span);
      continue;
    }
    const text = body.slice(span.start, span.end);
    const parts = splitPlain(text, span.start);
    for (let k = 0; k < parts.length; k += 1) {
      const part = parts[k];
      // A hand edit over several syllables (a multi-syllable suggestion) is one piece.
      const wide = (manuals || []).find((m) => m.origStart === part.start && m.origEnd > part.end);
      if (wide) {
        pieces.push({ kind: "plain", text: wide.text, origStart: wide.origStart, origEnd: wide.origEnd, hint: null });
        while (k + 1 < parts.length && parts[k + 1].start < wide.origEnd) k += 1;
        continue;
      }
      const edit = (manuals || []).find((m) => m.origStart === part.start && m.origEnd === part.end);
      const hint = part.text.trim()
        ? (hints || []).find((h) => part.start < h.orig_end && part.end > h.orig_start) : null;
      pieces.push({
        kind: "plain", text: edit ? edit.text : part.text,
        origStart: part.start, origEnd: part.end, hint: edit ? null : (hint || null),
      });
    }
  }
  return pieces;
}

// When the model flags two (or more) neighbouring syllables, render them as ONE
// continuous highlight instead of separate pills with a seam. This walks the
// piece list and tags each change piece with its position in a run
// (start/mid/end); a pure-separator plain piece (tsheg ་ / shad ། / space) that
// sits between two flagged syllables becomes a highlighted "bridge" so the block
// reads unbroken. A lone flagged syllable keeps its normal rounded pill.
export function decorateRuns(pieces) {
  const isChange = (p) => p && p.kind !== "plain" && !p.hidden;
  const isSep = (p) => p && p.kind === "plain" && /^[\s་།༔]+$/.test(String(p.text || ""));
  const out = pieces.map((p) => ({ ...p, runPos: null, bridge: false, bridgeKind: null }));
  let i = 0;
  while (i < pieces.length) {
    if (!isChange(pieces[i])) { i += 1; continue; }
    const members = [i];
    let j = i;
    for (;;) {
      let k = j + 1;
      const seps = [];
      while (k < pieces.length && isSep(pieces[k])) { seps.push(k); k += 1; }
      if (k < pieces.length && isChange(pieces[k])) { members.push(...seps, k); j = k; }
      else break;
    }
    if (members.length > 1) {
      const first = members[0];
      const last = members[members.length - 1];
      const leadKind = out[first].kind;
      for (const idx of members) {
        out[idx].runPos = idx === first ? "start" : idx === last ? "end" : "mid";
        if (pieces[idx].kind === "plain") {
          out[idx].bridge = true;
          out[idx].bridgeKind = leadKind;
        }
      }
    }
    i = j + 1;
  }
  return out;
}

function saveAction(original, suggestion, finalText) {
  if (finalText === suggestion) return { action: "accept" };
  if (finalText === original) return { action: "keep" };
  return { action: "edit", final_text: finalText };
}

const POPOVER_WIDTH = 340;

function popoverStyle(rect) {
  if (!rect || typeof window === "undefined") return { top: "30%", left: "50%", transform: "translateX(-50%)" };
  const left = Math.max(8, Math.min(rect.left, window.innerWidth - POPOVER_WIDTH - 8));
  if (rect.bottom > window.innerHeight * 0.6) {
    return { left, bottom: Math.max(8, window.innerHeight - rect.top + 4) };
  }
  return { left, top: rect.bottom + 4 };
}

// One sentence of the book. Memoised: on a hover, a decision or a poll only
// the sentences that changed are redrawn, not the whole book.
const SegmentText = memo(function SegmentText({
  seg, base, far, decisions, segManuals, hiddenSteps, activeKey, focusId, actions,
}) {
  const elRef = useRef(null);
  const register = useCallback((el) => {
    if (elRef.current && elRef.current !== el) actions.current.track(elRef.current, false);
    elRef.current = el;
    if (el) actions.current.track(el, true);
  }, [actions]);
  // Far from the screen: the same characters as plain text, so the page
  // keeps its full length and layout but costs almost nothing.
  if (far) {
    return <span ref={register} className="seg" data-seg={seg.id}>{base}</span>;
  }
  const segChanges = changesOf(seg, base);
  const hints = base === seg.original_text ? (seg.suggestions || []) : [];
  const local = {};
  for (const ch of segChanges) {
    const choice = decisions[`${seg.id}:${ch.origStart}`];
    if (choice) local[ch.origStart] = choice;
  }
  const mine = segManuals || [];
  // An off step is not applied: its changes show the original text with
  // no highlight, even if decided. A hand edit there is the reviewer's
  // own text, so it still shows.
  const applied = segChanges.filter((ch) => !hiddenSteps.has(stepOf(ch))
    || mine.some((m) => m.origStart === ch.origStart));
  const pieces = decorateRuns(
    segmentPieces(base, applied, local, mine, hints)
      // BoOrtho hints from an off step are not shown either.
      .map((pc) => (pc.kind === "plain" && pc.hint && hiddenSteps.has(pc.hint.step)
        ? { ...pc, hint: null } : pc)));
  return (
    <span ref={register} className="seg" data-seg={seg.id}>
      {pieces.map((piece, n) => (
        piece.kind === "plain" ? (
          // A separator (tsheg/shad) between two flagged syllables is a
          // highlighted bridge so the run reads as one block.
          piece.bridge ? (
            <span key={n} className={"syl-bridge " + piece.bridgeKind}>{piece.text}</span>
          ) : piece.text.trim() ? (
            <button
              key={n}
              type="button"
              className={"syl" + (piece.hint ? ` syl-hint step-${piece.hint.step}` : "")
                + (activeKey === `${seg.id}:${piece.origStart}` ? " selected" : "")}
              title={piece.hint
                ? `BoOrtho suggests ${piece.hint.source} → ${piece.hint.target} (${normLabel(piece.hint)}). Not applied — click to choose.`
                : "Click to edit this syllable."}
              onClick={(e) => actions.current.openEditor(
                { segmentId: seg.id, origStart: piece.origStart, origEnd: piece.origEnd },
                piece.text, e.currentTarget)}
            >
              {piece.text}
            </button>
          ) : (
            <span key={n}>{piece.text}</span>
          )
        ) : (
          <button
            key={n}
            type="button"
            data-change-id={`${seg.id}:${piece.change.origStart}`}
            title={piece.change.origin === "boortho"
              ? `BoOrtho · ${normLabel(piece.change.norm)}` : undefined}
            className={"syl syl-change " + piece.kind
              + (piece.change.origin === "boortho" ? " via-boortho" : "")
              + ` step-${stepOf(piece.change)}`
              + (piece.hidden ? " hl-off" : "")
              + (piece.runPos ? " run-" + piece.runPos : "")
              + (activeKey === `${seg.id}:${piece.change.origStart}` ? " selected" : "")
              + (focusId === `${seg.id}:${piece.change.origStart}` ? " focus" : "")}
            onMouseEnter={() => actions.current.hoverOpen({
              ...piece.change,
              segmentId: seg.id,
              id: `${seg.id}:${piece.change.origStart}`,
            })}
            onMouseLeave={() => actions.current.hoverLeave()}
            onClick={() => actions.current.goTo({
              ...piece.change,
              segmentId: seg.id,
              id: `${seg.id}:${piece.change.origStart}`,
            }, { scroll: false })}
          >
            {piece.text}
          </button>
        )
      ))}
      {/* Line breaks that end this piece (the shown body leaves them
          out). Nothing else is added between pieces: they join back
          into the uploaded text exactly, so the page keeps the file's
          own lines and paragraphs rather than one block per sentence. */}
      {(base.match(/\n+$/) || [""])[0]}
    </span>
  );
}, (a, b) => a.seg === b.seg && a.base === b.base && a.far === b.far
  && a.decidedSig === b.decidedSig && a.segManuals === b.segManuals
  && a.hiddenSteps === b.hiddenSteps && a.activeKey === b.activeKey
  && a.focusId === b.focusId && a.actions === b.actions);

export default function ReviewScreen() {
  const { collapsed } = useSidebar();
  const [params] = useSearchParams();
  const docId = params.get("doc");

  const [doc, setDoc] = useState(null);
  const [segments, setSegments] = useState(null);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const [decisions, setDecisions] = useState({});
  // Latest decisions for effects that should not re-run on every decision.
  const [manuals, setManuals] = useState({});
  const [sources, setSources] = useState({});
  const [history, setHistory] = useState([]);
  const [focusId, setFocusId] = useState(null);
  const inputRef = useRef(null);
  const openTimer = useRef(null);
  const closeTimer = useRef(null);
  // Steps switched off in the filter. An off step is NOT applied: its changes
  // read as the original text and are saved and downloaded that way. Toggling a
  // step re-saves the segments it touches (see `resaveForSteps`), so the screen,
  // the database and the download always agree.
  const [hiddenSteps, setHiddenSteps] = useState(() => new Set());
  const [missed, setMissed] = useState(null);
  const [missedText, setMissedText] = useState("");
  // Where the last segments read stopped, so the next look asks only for newer.
  const cursorRef = useRef(null);
  // Segments near the screen. Only these are drawn with highlights and
  // buttons; the rest of a book is drawn as plain text (same characters, same
  // layout), so a thousand-page book scrolls without the page freezing.
  const [near, setNear] = useState(null);  // null: draw everything (no observer)
  const scrollRef = useRef(null);
  const observerRef = useRef(null);
  const nearRef = useRef(new Set());

  useEffect(() => {
    let alive = true;
    if (!docId) { setError("No document selected."); setSegments([]); return; }
    getDocumentSegments(docId)
      .then((data) => {
        if (!alive) return;
        cursorRef.current = data.cursor || null;
        setDoc(data.document);
        setSegments(data.segments);
        const initial = {};
        const loadedManuals = {};
        for (const seg of data.segments) {
          const changes = changesOf(seg, seg.original_text);
          // A review made against an older model run says nothing about this
          // suggestion, so it must not hide the model's changes.
          const current = seg.my_review && seg.my_review.model_version === seg.model_version
            ? seg.my_review
            : null;
          if (!current || current.flagged) continue;
          const mine = syllableChanges(seg.original_text, bodyOf(current.final_text));
          const sameSpan = (x, y) => x.origStart === y.origStart && x.origEnd === y.origEnd;
          const hand = [];
          for (const ch of changes) {
            const key = `${seg.id}:${ch.origStart}`;
            // A merged change is accepted only if every part of it was; kept if
            // none was; otherwise the saved text there is a hand edit.
            const theirs = ch.parts.map((p) => mine.find((u) => sameSpan(u, p)));
            if (theirs.every((u) => !u)) initial[key] = "keep";
            else if (theirs.every((u, n) => u && u.suggestion === ch.parts[n].suggestion)) initial[key] = "accept";
            else {
              initial[key] = "edit";
              const text = ch.parts.map((p, n) => (theirs[n] ? theirs[n].suggestion : p.original)).join("");
              hand.push({ origStart: ch.origStart, origEnd: ch.origEnd, text });
            }
          }
          for (const u of mine) {
            if (!changes.some((ch) => ch.parts.some((p) => sameSpan(u, p)))) {
              hand.push({ origStart: u.origStart, origEnd: u.origEnd, text: u.suggestion });
            }
          }
          if (hand.length) loadedManuals[seg.id] = hand;
        }
        setDecisions(initial);
        setManuals(loadedManuals);
      })
      .catch((e) => alive && setError(e?.message || "Could not load the document."));
    return () => { alive = false; };
  }, [docId]);

  // Progressive reveal: while the model is still scoring (status new/processing),
  // re-fetch and fold freshly-scored suggestions into the segments already on
  // screen. A reader can start on the first batch while the rest stream in. We
  // only patch segments that had no suggestion yet and that the reader has not
  // reviewed, so in-progress decisions are never disturbed.
  useEffect(() => {
    if (!docId || !doc) return undefined;
    const preparing = doc.status === "new" || doc.status === "processing";
    if (!preparing) return undefined;
    let alive = true;
    const tick = async () => {
      try {
        // Only what was checked since the last look (a book is not re-read).
        const data = await getDocumentSegments(docId, cursorRef.current);
        if (!alive) return;
        if (data.cursor) cursorRef.current = data.cursor;
        setDoc(data.document);
        setSegments((prev) => {
          if (!prev) return data.segments;
          const fresh = new Map(data.segments.map((s) => [s.id, s]));
          let changed = false;
          const next = prev.map((s) => {
            const f = fresh.get(s.id);
            // New for this sentence: the model's result, or (earlier) the
            // abbreviation + variants pre-pass. Never over a sentence the
            // reader has already saved.
            if (f && !s.my_review && s.model_version == null
                && (f.model_version != null || f.tispell_output !== s.tispell_output)) {
              // Take the BoOrtho records too: without them every change is
              // shown as the model's until the page is reloaded.
              changed = true;
              return { ...s, tispell_output: f.tispell_output, confidence: f.confidence, model_version: f.model_version, norm_changes: f.norm_changes, suggestions: f.suggestions };
            }
            return s;
          });
          // Nothing new: keep the same list so the page does not redraw.
          return changed ? next : prev;
        });
      } catch {
        // Transient failure — keep polling; the next tick may succeed.
      }
    };
    const timer = setInterval(tick, 2500);
    return () => { alive = false; clearInterval(timer); };
  }, [docId, doc]);

  const baseFor = useCallback((seg) => (sources[seg.id] != null ? sources[seg.id] : seg.original_text), [sources]);

  const changes = useMemo(() => {
    const rows = [];
    for (const seg of segments || []) {
      const base = sources[seg.id] != null ? sources[seg.id] : seg.original_text;
      for (const ch of changesOf(seg, base)) {
        rows.push({ ...ch, segmentId: seg.id, id: `${seg.id}:${ch.origStart}` });
      }
    }
    return rows;
  }, [segments, sources]);

  // The changes in play: every step that is on, plus anything already decided.
  const activeChanges = appliedChanges(changes, hiddenSteps);
  const openChanges = activeChanges.filter((ch) => !decisions[ch.id]);

  // How many highlights each step has in this document (changes + suggestions).
  const stepCounts = useMemo(() => {
    const counts = {};
    for (const ch of changes) counts[stepOf(ch)] = (counts[stepOf(ch)] || 0) + 1;
    for (const seg of segments || []) {
      for (const sg of seg.suggestions || []) counts[sg.step] = (counts[sg.step] || 0) + 1;
    }
    return counts;
  }, [changes, segments]);


  const applyReview = useCallback((segmentId, review) => {
    setSegments((segs) => segs.map((s) => (s.id === segmentId ? { ...s, my_review: review } : s)));
  }, []);

  const segmentById = useCallback((id) => (segments || []).find((s) => s.id === id), [segments]);

  // BoOrtho's suggestions for the word(s) the popup is open on.
  const suggestionsAt = useCallback((info) => {
    const seg = info && (segments || []).find((x) => x.id === info.segmentId);
    if (!seg || baseFor(seg) !== seg.original_text) return [];
    return (seg.suggestions || []).filter(
      (sg) => sg.orig_start < info.origEnd && sg.orig_end > info.origStart);
  }, [segments, baseFor]);

  const openEditor = useCallback((info, text, element) => {
    const rect = element ? element.getBoundingClientRect() : null;
    setMissed({
      ...info,
      originalText: text,
      rect: rect ? { left: rect.left, top: rect.top, bottom: rect.bottom } : null,
    });
    setMissedText(text);
  }, []);

  const shownText = useCallback((ch) => {
    const hand = (manuals[ch.segmentId] || []).find((m) => m.origStart === ch.origStart);
    if (hand) return hand.text;
    return decisions[ch.id] === "keep" ? ch.original : ch.suggestion;
  }, [manuals, decisions]);

  // Stable handle to the latest handlers, so passing them to each sentence
  // does not make every sentence redraw.
  const actionsRef = useRef({});
  // Watch which sentences are near the screen (a screenful or two above and
  // below), so only those get highlights and buttons. Each sentence registers
  // itself as it appears (``track``), so this works whenever the page is drawn.
  const tracked = useRef(new Set());
  const nearFlush = useRef(0);
  const getObserver = useCallback(() => {
    if (observerRef.current || typeof IntersectionObserver === "undefined"
        || !scrollRef.current) return observerRef.current;
    observerRef.current = new IntersectionObserver((entries) => {
      let changed = false;
      for (const e of entries) {
        const id = Number(e.target.dataset.seg);
        if (e.isIntersecting && !nearRef.current.has(id)) {
          nearRef.current.add(id); changed = true;
        } else if (!e.isIntersecting && nearRef.current.has(id)) {
          nearRef.current.delete(id); changed = true;
        }
      }
      if (changed && !nearFlush.current) {
        nearFlush.current = requestAnimationFrame(() => {
          nearFlush.current = 0;
          setNear(new Set(nearRef.current));
        });
      }
    }, { root: scrollRef.current, rootMargin: "1500px 0px" });
    for (const el of tracked.current) observerRef.current.observe(el);
    return observerRef.current;
  }, []);
  const track = useCallback((el, on) => {
    if (on) tracked.current.add(el); else tracked.current.delete(el);
    const ob = getObserver();
    if (ob) { if (on) ob.observe(el); else ob.unobserve(el); }
  }, [getObserver]);
  const setScrollRoot = useCallback((el) => {
    if (observerRef.current) { observerRef.current.disconnect(); observerRef.current = null; }
    scrollRef.current = el;
    if (el) getObserver();
  }, [getObserver]);
  useEffect(() => () => { if (observerRef.current) observerRef.current.disconnect(); }, []);

  // While a book is being checked, tell the checker where the reader is, so
  // the sentences on screen are checked next.
  const lastFocus = useRef(null);
  useEffect(() => {
    if (!near || !segments || !doc) return undefined;
    if (doc.status !== "new" && doc.status !== "processing") return undefined;
    const t = setTimeout(() => {
      let first = null;
      for (const seg of segments) {
        if (near.has(seg.id) && (first == null || seg.index < first)) first = seg.index;
      }
      if (first != null && first !== lastFocus.current) {
        lastFocus.current = first;
        setReadingFocus(docId, first);
      }
    }, 800);
    return () => clearTimeout(t);
  }, [near, segments, doc, docId]);

  const goTo = useCallback((ch, { scroll = true, hover = false, retried = false } = {}) => {
    const el = document.querySelector(`[data-change-id="${ch.id}"]`);
    if (!el && !retried) {
      // Far away in a book its sentence is plain text: bring it on screen so it
      // is drawn with its highlights, then open the change.
      const segEl = document.querySelector(`[data-seg="${ch.segmentId}"]`);
      if (segEl) {
        nearRef.current.add(ch.segmentId);
        setNear((cur) => (cur == null ? cur : new Set(nearRef.current)));
        if (segEl.scrollIntoView) segEl.scrollIntoView({ block: "center" });
        requestAnimationFrame(() => requestAnimationFrame(
          () => goTo(ch, { scroll, hover, retried: true })));
        return;
      }
    }
    setFocusId(ch.id);
    if (scroll && el && el.scrollIntoView) el.scrollIntoView({ block: "center" });
    openEditor(
      { segmentId: ch.segmentId, origStart: ch.origStart, origEnd: ch.origEnd, change: ch, hover },
      shownText(ch),
      el
    );
  }, [openEditor, shownText]);

  // Hovering a change shows its popover; leaving closes it unless you started typing.
  const hoverOpen = useCallback((ch) => {
    clearTimeout(closeTimer.current);
    clearTimeout(openTimer.current);
    openTimer.current = setTimeout(() => {
      goTo(ch, { scroll: false, hover: true });
    }, 120);
  }, [goTo]);

  const hoverLeave = useCallback(() => {
    clearTimeout(openTimer.current);
    clearTimeout(closeTimer.current);
    closeTimer.current = setTimeout(() => {
      setMissed((current) => (current && current.hover ? null : current));
    }, 250);
  }, []);
  actionsRef.current = { openEditor, hoverOpen, hoverLeave, goTo, track };

  const keepOpen = useCallback(() => clearTimeout(closeTimer.current), []);

  const pin = useCallback(() => {
    clearTimeout(closeTimer.current);
    setMissed((current) => (current && current.hover ? { ...current, hover: false } : current));
  }, []);

  useEffect(() => () => {
    clearTimeout(openTimer.current);
    clearTimeout(closeTimer.current);
  }, []);

  const choose = useCallback(async (change, choice) => {
    const seg = segmentById(change.segmentId);
    if (!seg || busy) return;
    const base = baseFor(seg);
    const segChanges = changesOf(seg, base);
    const wasOpen = !decisions[change.id] && !(missed && missed.hover);
    const next = { ...decisions, [change.id]: choice };
    const nextManuals = (manuals[seg.id] || []).filter((m) => m.origStart !== change.origStart);
    const local = {};
    for (const ch of segChanges) {
      const key = `${seg.id}:${ch.origStart}`;
      if (next[key]) local[ch.origStart] = next[key];
    }
    const eff = effectiveDecisions(segChanges, local, hiddenSteps);
    const finalText = withNewline(
      seg.original_text,
      composeBody(base, segChanges, eff, nextManuals)
    );
    const provenance = buildProvenance(base, segChanges, eff, nextManuals);
    setBusy(true);
    setError(null);
    try {
      const review = await submitReview(seg.id, {
        ...saveAction(seg.original_text, seg.tispell_output ?? seg.original_text, finalText),
        provenance,
        suggestion_feedback: suggestionFeedback(seg, base, nextManuals),
      });
      applyReview(seg.id, review);
      setHistory((h) => [...h, { segmentId: seg.id, decisions, manuals: manuals[seg.id] || [] }]);
      setManuals((prev) => ({ ...prev, [seg.id]: nextManuals }));
      setDecisions(next);
      setMissed(null);
      // A first decision moves on to the next change still waiting.
      if (wasOpen) {
        const at = changes.findIndex((c) => c.id === change.id);
        const ordered = [...changes.slice(at + 1), ...changes.slice(0, at)];
        const upcoming = ordered.find((c) => !next[c.id]);
        if (upcoming) goTo({ ...upcoming });
      }
    } catch (e) {
      setError(e?.message || "Could not save your review.");
    } finally {
      setBusy(false);
    }
  }, [segmentById, busy, decisions, manuals, applyReview, baseFor, changes, goTo, missed, hiddenSteps]);

  const saveMissed = useCallback(async (override) => {
    if (!missed || busy) return;
    const rs = override ? override.origStart : missed.origStart;
    const re = override ? override.origEnd : missed.origEnd;
    const typed = override ? override.text : missedText;
    const seg = segmentById(missed.segmentId);
    if (!seg) return;
    const base = baseFor(seg);
    const segChanges = changesOf(seg, base);
    const change = segChanges.find((ch) => ch.origStart === rs && ch.origEnd === re);
    const changeKey = `${seg.id}:${rs}`;
    const nextDecisions = { ...decisions };
    let nextList = (manuals[seg.id] || []).filter((edit) => !(edit.origStart < re && edit.origEnd > rs));
    if (change && typed === change.suggestion) {
      nextDecisions[changeKey] = "accept";
    } else if (change && typed === change.original) {
      nextDecisions[changeKey] = "keep";
    } else {
      nextList = [...nextList, { origStart: rs, origEnd: re, text: typed }];
      if (change) nextDecisions[changeKey] = "edit";
    }
    const local = {};
    for (const ch of segChanges) {
      const choice = nextDecisions[`${seg.id}:${ch.origStart}`];
      if (choice) local[ch.origStart] = choice;
    }
    const eff = effectiveDecisions(segChanges, local, hiddenSteps);
    const finalText = withNewline(seg.original_text, composeBody(base, segChanges, eff, nextList));
    const provenance = buildProvenance(base, segChanges, eff, nextList);
    setBusy(true);
    setError(null);
    try {
      const review = await submitReview(seg.id, {
        ...saveAction(seg.original_text, seg.tispell_output ?? seg.original_text, finalText),
        provenance,
        suggestion_feedback: suggestionFeedback(seg, base, nextList),
      });
      applyReview(seg.id, review);
      setHistory((h) => [...h, { segmentId: seg.id, decisions, manuals: manuals[seg.id] || [] }]);
      setManuals((prev) => ({ ...prev, [seg.id]: nextList }));
      setDecisions(nextDecisions);
      setMissed(null);
      setMissedText("");
    } catch (e) {
      setError(e?.message || "Could not save your edit.");
    } finally {
      setBusy(false);
    }
  }, [missed, missedText, busy, decisions, manuals, segmentById, applyReview, baseFor]);


  // Prev/Next (and Enter) move only through the highlights on screen: an off
  // step's undecided changes are not applied, so there is nothing to visit.
  const jump = useCallback((direction) => {
    const shown = appliedChanges(changes, hiddenSteps);
    if (shown.length === 0) return;
    const at = focusId ? shown.findIndex((c) => c.id === focusId) : -1;
    const n = shown.length;
    if (direction < 0) {
      goTo(shown[(at - 1 + n) % n]);
      return;
    }
    const ordered = [...shown.slice(at + 1), ...shown.slice(0, at + 1)];
    goTo(ordered.find((c) => !decisions[c.id]) || ordered[0]);
  }, [changes, hiddenSteps, focusId, decisions, goTo]);

  // Turning a step off closes the popup if it was open on one of that step's
  // changes (that change is no longer shown).
  useEffect(() => {
    setMissed((current) => (current && current.change && hiddenSteps.has(stepOf(current.change))
      ? null : current));
  }, [hiddenSteps]);

  useEffect(() => {
    if (!missed) return undefined;
    const onKey = (event) => {
      if (event.key === "Escape") { setMissed(null); return; }
      const tag = event.target && event.target.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || !missed.change) return;
      if (event.metaKey || event.ctrlKey || event.altKey) return;
      const key = event.key.toLowerCase();
      if (key === "a") { event.preventDefault(); choose(missed.change, "accept"); }
      else if (key === "k") { event.preventDefault(); choose(missed.change, "keep"); }
      else if (key === "enter") { event.preventDefault(); jump(1); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [missed, choose, jump]);

  const undo = useCallback(async () => {
    const last = history[history.length - 1];
    if (!last || busy) return;
    const seg = segmentById(last.segmentId);
    if (!seg) return;
    const base = baseFor(seg);
    const segChanges = changesOf(seg, base);
    const local = {};
    for (const ch of segChanges) {
      const choice = last.decisions[`${seg.id}:${ch.origStart}`];
      if (choice) local[ch.origStart] = choice;
    }
    setBusy(true);
    setError(null);
    try {
      if (Object.keys(local).length === 0 && last.manuals.length === 0) {
        await clearReview(seg.id);
        applyReview(seg.id, null);
      } else {
        const eff = effectiveDecisions(segChanges, local, hiddenSteps);
        const finalText = withNewline(seg.original_text, composeBody(base, segChanges, eff, last.manuals));
        const review = await submitReview(seg.id, {
          ...saveAction(seg.original_text, seg.tispell_output ?? seg.original_text, finalText),
          provenance: buildProvenance(base, segChanges, eff, last.manuals),
        });
        applyReview(seg.id, review);
      }
      setDecisions(last.decisions);
      setManuals((prev) => ({ ...prev, [seg.id]: last.manuals }));
      setHistory((h) => h.slice(0, -1));
      setMissed(null);
    } catch (e) {
      setError(e?.message || "Could not undo that.");
    } finally {
      setBusy(false);
    }
  }, [history, busy, segmentById, baseFor, applyReview, hiddenSteps]);

  // Filename for the corrected download. Titles are unique per user (the backend
  // numbers repeats as "demo-book (2)"), so the title alone distinguishes files;
  // "-corrected" marks it as the output rather than the original.
  const titleSlug = (doc?.title || "document").replace(/[^\wༀ-࿿-]+/g, "_").replace(/_+$/g, "").slice(0, 55) || "document";
  const slug = `${titleSlug}-corrected`;

  // After a step is switched on or off, bring every saved segment in line with
  // it: an off step's accepted changes go back to the original text, and come
  // back when the step is switched on again. Only segments the reviewer already
  // saved, and whose saved text would change, are written.
  const resaveForSteps = useCallback(async (nextHidden) => {
    const writes = [];
    for (const seg of segments || []) {
      if (!seg.my_review) continue;
      const base = baseFor(seg);
      const segChanges = changesOf(seg, base);
      const segManuals = manuals[seg.id] || [];
      const local = {};
      for (const ch of segChanges) {
        const choice = decisions[`${seg.id}:${ch.origStart}`];
        if (choice) local[ch.origStart] = choice;
      }
      if (!Object.keys(local).length && !segManuals.length) continue;
      const eff = effectiveDecisions(segChanges, local, nextHidden);
      const finalText = withNewline(seg.original_text, composeBody(base, segChanges, eff, segManuals));
      if (finalText === seg.my_review.final_text) continue;
      writes.push({ seg, finalText, provenance: buildProvenance(base, segChanges, eff, segManuals) });
    }
    if (!writes.length) return;
    setBusy(true);
    setError(null);
    try {
      for (const w of writes) {
        const review = await submitReview(w.seg.id, {
          ...saveAction(w.seg.original_text, w.seg.tispell_output ?? w.seg.original_text, w.finalText),
          provenance: w.provenance,
        });
        applyReview(w.seg.id, review);
      }
    } catch (e) {
      setError(e?.message || "Could not save the step change.");
    } finally {
      setBusy(false);
    }
  }, [segments, baseFor, manuals, decisions, applyReview]);

  const onToggleStep = useCallback((key) => {
    if (busy) return;
    const next = new Set(hiddenSteps);
    if (next.has(key)) next.delete(key); else next.add(key);
    setHiddenSteps(next);
    resaveForSteps(next);
  }, [busy, hiddenSteps, resaveForSteps]);

  const onExportText = useCallback(async () => {
    try {
      const data = await getRecombined(docId);
      downloadText(`${slug}.txt`, data.text);
    } catch (e) {
      setError(e?.message || "Could not build the corrected text.");
    }
  }, [docId, slug]);

  const onExportDocx = useCallback(async () => {
    try {
      const data = await getRecombined(docId);
      downloadDocx(`${slug}.docx`, data.text || "");
    } catch (e) {
      setError(e?.message || "Could not build the Word document.");
    }
  }, [docId, slug]);

  if (error && !segments) {
    return (
      <main className="review-wrap">
        <div className="banner error" role="alert">{error}</div>
        <Link className="btn ghost sm" to="/">← Home</Link>
      </main>
    );
  }
  if (segments === null) return <main className="review-wrap"><div className="skeleton" /></main>;
  if (segments.length === 0) {
    return (
      <main className="review-wrap">
        <p>This document has no text to review.</p>
        <Link className="btn ghost sm" to="/">← Home</Link>
      </main>
    );
  }

  const preparing = !!doc && (doc.status === "new" || doc.status === "processing");
  const scoredCount = segments.filter((s) => s.model_version != null || s.my_review).length;
  // Keep the loading veil over the whole document until the first batch (20, or
  // the whole doc if it's shorter) is ready, then lift it all at once. The rest
  // keep streaming in behind the reader.
  const revealAt = Math.min(20, segments.length);
  const showOverlay = preparing && scoredCount < revealAt;
  const failed = !!doc && doc.status === "failed";
  // Never say "no issues" before the check has finished (or when it failed).
  const checking = `Checking spelling… ${scoredCount} of ${segments.length} sentences`;
  const progressText = failed ? "Spell check failed"
    : changes.length === 0 ? (preparing ? checking : "No spelling issues found")
    : `${activeChanges.length - openChanges.length} of ${activeChanges.length} decided`
      + (preparing ? ` · checking ${scoredCount} of ${segments.length}` : "");
  const hintText = failed
    ? "The spell check stopped with an error. Delete this document and upload it again."
    : changes.length === 0
      ? (preparing ? "Still checking. Suggestions appear here as they are ready."
        : "No spelling issues found. Click any syllable to edit it.")
      : "Hover a highlighted syllable to accept, keep or edit it. Keys: A accept, K keep, Enter next.";

  return (
    <div className="shell">
      <Sidebar />
      <main className="review-wrap book review-main">
      <header className="review-top">
        {collapsed && <PanelToggle variant="header" />}
        <div className="review-doc-title">{doc?.title}</div>
        <div className="review-progress" role="status">{progressText}</div>
        {changes.length > 0 && (
          <div className="review-jump">
            <button className="btn ghost sm" onClick={() => jump(-1)} title="Previous change">↑ Prev</button>
            <button className="btn ghost sm" onClick={() => jump(1)} title="Next change waiting for you">Next ↓</button>
          </div>
        )}
        <button className="btn ghost sm" onClick={undo} disabled={busy || history.length === 0}
          title="Go back one change">
          ↶ Undo
        </button>
        <div className="review-export">
          <button className="btn ghost sm" onClick={onExportText} title="Download the corrected document as a text file">
            ⤓ Corrected .txt
          </button>
          <button className="btn ghost sm" onClick={onExportDocx} title="Download the corrected document as a Word file">
            ⤓ Corrected .docx
          </button>
        </div>
      </header>

      {error && <div className="banner error" role="alert">{error}</div>}

      <p className="tib muted review-hint">{hintText}</p>
      {STEPS.some((st) => stepCounts[st.key]) && (
        <div className="step-filter" role="group" aria-label="Apply changes from these steps">
          {STEPS.map((st) => {
            const count = stepCounts[st.key] || 0;
            const on = !hiddenSteps.has(st.key);
            return (
              <button
                key={st.key}
                type="button"
                className={`step-chip step-${st.key}`}
                aria-pressed={on}
                disabled={count === 0 || busy}
                title={count === 0 ? `${st.label}: nothing in this document`
                  : on ? `Don't apply ${st.label} changes (keep the original text)` : `Apply ${st.label} changes`}
                onClick={() => onToggleStep(st.key)}
              >
                <span className="step-dot" aria-hidden="true" />
                <span>{st.label}</span>
                <span className="step-count">{count}</span>
              </button>
            );
          })}
        </div>
      )}
      <div className="review-scroll" ref={setScrollRoot}>
        {showOverlay && (
          <div className="prep-float" role="status" aria-live="polite">
            <span className="prep-spinner" aria-hidden="true" />
            <span>Checking spelling…</span>
          </div>
        )}
        <div className={"review-cols" + (showOverlay ? " dimmed" : "")}>
      <div className="book-pane">
        <p className="book-text tib">
          {/* The syllable whose popover is open right now — highlighted so the
              selection and its editor read as one interaction. */}
          {(() => {
            const activeKey = missed ? `${missed.segmentId}:${missed.origStart}` : null;
            // Each sentence's own decisions as a short key, so a sentence is
            // only redrawn when something about IT changed.
            const decidedSig = {};
            for (const k of Object.keys(decisions)) {
              const sid = k.slice(0, k.indexOf(":"));
              decidedSig[sid] = (decidedSig[sid] || "") + k + "=" + decisions[k] + ";";
            }
            const segOf = (key) => (key ? Number(key.slice(0, key.indexOf(":"))) : null);
            const activeSeg = segOf(activeKey);
            const focusSeg = segOf(focusId);
            return segments.map((seg) => (
              <SegmentText
                key={seg.id}
                seg={seg}
                base={sources[seg.id] != null ? sources[seg.id] : seg.original_text}
                far={near != null && !near.has(seg.id)}
                decisions={decisions}
                decidedSig={decidedSig[seg.id] || ""}
                segManuals={manuals[seg.id]}
                hiddenSteps={hiddenSteps}
                activeKey={activeSeg === seg.id ? activeKey : null}
                focusId={focusSeg === seg.id ? focusId : null}
                actions={actionsRef}
              />
            ));
          })()}
        </p>
      </div>
        </div>
      </div>

      {missed && (
        <>
          {!missed.hover && <div className="popover-backdrop" onMouseDown={() => setMissed(null)} />}
          <div
            className="popover"
            onMouseEnter={keepOpen}
            onMouseLeave={missed.hover ? hoverLeave : undefined}
            role="dialog"
            aria-label="Edit syllable"
            style={popoverStyle(missed.rect)}
          >
            {missed.change && missed.change.origin === "boortho" && (
              <div className="popover-origin">BoOrtho · {normLabel(missed.change.norm)}</div>
            )}
            {missed.change && (
              <div className="popover-choice">
                <span className="popover-count">
                  Change {activeChanges.findIndex((c) => c.id === missed.change.id) + 1} of {activeChanges.length}
                </span>
                <span className="tib">{missed.change.original}</span>
                <span className="diff-arrow">→</span>
                <span className="tib">{missed.change.suggestion}</span>
                <button className="btn primary sm" disabled={busy} onClick={() => choose(missed.change, "accept")}>
                  Accept
                </button>
                <button className="btn sm" disabled={busy} onClick={() => choose(missed.change, "keep")}>
                  Keep
                </button>
                <button className="btn ghost sm" onClick={() => inputRef.current && inputRef.current.focus()}>
                  Edit
                </button>
              </div>
            )}
            {suggestionsAt(missed).length > 0 && (
              <div className="popover-suggest">
                <div className="popover-origin">BoOrtho suggests</div>
                {suggestionsAt(missed).map((sg) => (
                  <button
                    key={sg.key}
                    type="button"
                    className={`btn sm suggest-btn step-${sg.step}`}
                    disabled={busy}
                    title={`${sg.source} → ${sg.target}`}
                    onClick={() => saveMissed({ origStart: sg.orig_start, origEnd: sg.orig_end, text: sg.replacement })}
                  >
                    <span className="tib">{sg.target}</span>
                    <small className="suggest-step">{sg.replacement_type}</small>
                  </button>
                ))}
              </div>
            )}
            <div className="flag-prompt">Or type the spelling you want.</div>
            <input
              ref={inputRef}
              autoFocus={!missed.change}
              className="tib edit-area"
              value={missedText}
              onChange={(e) => setMissedText(e.target.value)}
              onFocus={pin}
              onKeyDown={(e) => { if (e.key === "Enter" && missedText !== missed.originalText) saveMissed(); }}
            />
            <div className="edit-actions">
              <button className="btn primary sm" disabled={busy || missedText === missed.originalText} onClick={() => saveMissed()}>
                Save edit
              </button>
              <button className="btn ghost sm" onClick={() => setMissed(null)}>Cancel</button>
            </div>
          </div>
        </>
      )}
      </main>
    </div>
  );
}
