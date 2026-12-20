const $ = (selector, context = document) => context.querySelector(selector);
const editor = $("#editor");
const toast = $("#toast");
const state = {
  styles: [],
  pronunciations: [],
  undo: [],
  redo: [],
  sectionUndo: new Map(),
  sectionRedo: new Map(),
  lastValue: "",
  selectedStyles: new Set(),
  quickStyleIds: [],
  quickFilterSticky: false,
  sectionIndex: 0,
  sectionCount: 0,
  totalPages: 0,
  documentLoaded: false,
  pagesPerSection: 50,
  workspaceMode: "editor",
  activePage: "editor",
  previewPage: null,
  previewPageLoading: false,
  previewPageRequestId: 0,
  previewPageTarget: null,
  pageStart: 0,
  stylePreviewIds: [],
  editorHoverStyleId: null,
  currentButtonStyleIds: [],
  continueWhereLeftOff: true,
  restoringSession: false,
  preferredVoice: "",
  videoThumbnail: null,
  readingMap: null,
  readingCaretSection: null,
  editorRevision: 0,
  editedSections: new Set(),
  hasEdits: false,
  cursors: [],
  previewPlaying: false,
  previewPaused: false,
  previewPreparing: false,
  previewRequestId: 0,
  discardingSection: false,
  cursorOffset: 0,
  editorSelection: { start: 0, end: 0 },
  findMatch: null,
  cutCursorOffset: null,
  pauseInsertionRange: null,
  capturedReadingOffset: null,
  voiceCheckId: 0,
};
let toastTimer;
let sessionPersistTimer;
let sessionPersistChain = Promise.resolve();
let pausePersistChain = Promise.resolve();

function notify(message, error = false) {
  toast.textContent = message;
  toast.style.borderColor = error ? "#a95766" : "";
  toast.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toast.classList.add("hidden"), 3600);
}

function applyTheme(theme) {
  const selectedTheme = theme === "light" ? "light" : "dark";
  document.documentElement.dataset.theme = selectedTheme;
  const themeSelect = $("#theme-select");
  if (themeSelect) themeSelect.value = selectedTheme;
}

function editorText() {
  return editor.textContent || "";
}

function editorSnapshot() {
  return editor.innerHTML;
}

function remember() {
  const current = editorSnapshot();
  if (state.lastValue !== current) {
    state.undo.push(state.lastValue);
    if (state.undo.length > 100) state.undo.shift();
    state.redo = [];
    state.lastValue = current;
  }
}

function recordUndo() {
  state.undo.push(editorSnapshot());
  if (state.undo.length > 100) state.undo.shift();
  state.redo = [];
  state.lastValue = editorSnapshot();
  state.hasEdits = true;
}

function updateWordCount() {
  const text = editorText().trim();
  const count = text ? text.split(/\s+/).length : 0;
  $("#word-count").textContent = `${count.toLocaleString()} ${count === 1 ? "word" : "words"}`;
}

function updateCursorStatus() {
  $("#cursor-status").textContent = state.cursors.length
    ? `${state.cursors.length} CURSOR${state.cursors.length === 1 ? "" : "S"} ACTIVE`
    : "ALT + CLICK FOR MULTI-CURSOR";
}

function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[char]);
}

function renderStyledText(text, runs = [], pageBreaks = [], pageStart = 0) {
  editor.replaceChildren();
  let position = 0;
  const breaks = [...new Set(pageBreaks.map(Number).filter((offset) => offset > 0 && offset <= text.length))]
    .sort((left, right) => left - right);
  let runIndex = 0;
  let breakIndex = 0;
  while (position < text.length) {
    if (breaks[breakIndex] === position) {
      editor.append(createPageDivider(pageStart + breakIndex + 1));
      breakIndex += 1;
    }
    while (runIndex < runs.length && Number(runs[runIndex].end) <= position) runIndex += 1;
    const run = runs[runIndex];
    let end = run && Number(run.start) <= position && Number(run.end) > position
      ? Number(run.end)
      : runIndex < runs.length && Number(run.start) > position ? Number(run.start) : text.length;
    const nextBreak = breaks[breakIndex];
    if (nextBreak !== undefined) end = Math.min(end, nextBreak);
    end = Math.max(position + 1, Math.min(end, text.length));
    const value = text.slice(position, end);
    if (run && Number(run.start) <= position && Number(run.end) >= end) {
      const span = document.createElement("span");
      span.dataset.styleId = run.id;
      span.dataset.font = run.font;
      span.dataset.size = String(run.size);
      span.dataset.bold = String(Boolean(run.bold));
      span.dataset.italic = String(Boolean(run.italic));
      if (Number.isFinite(Number(run.page))) span.dataset.page = String(run.page);
      if (Number.isFinite(Number(run.top))) span.dataset.top = String(run.top);
      if (Number.isFinite(Number(run.bottom))) span.dataset.bottom = String(run.bottom);
      if (Number.isFinite(Number(run.pageHeight))) span.dataset.pageHeight = String(run.pageHeight);
      span.style.fontFamily = `"${String(run.font).replace(/["\\]/g, "")}", sans-serif`;
      span.style.fontSize = `${Number(run.size)}pt`;
      if (run.bold) span.style.fontWeight = "700";
      if (run.italic) span.style.fontStyle = "italic";
      span.textContent = value;
      editor.append(span);
    } else {
      editor.append(document.createTextNode(value));
    }
    position = end;
  }
  if (breaks[breakIndex] === text.length) {
    editor.append(createPageDivider(pageStart + breakIndex + 1));
  }
  if (!text.length) editor.append(document.createTextNode(""));
  renderStylePreview();
}

function setStylePreview(styleIds = []) {
  state.stylePreviewIds = [...new Set(styleIds)];
  renderStylePreview();
}

function renderStylePreview() {
  const previewIds = new Set(state.stylePreviewIds);
  editor.querySelectorAll("span[data-style-id]").forEach((span) => {
    span.classList.toggle("style-filter-preview-target", previewIds.has(span.dataset.styleId));
    span.classList.toggle("editor-hover-style-target", span.dataset.styleId === state.editorHoverStyleId);
  });
}

function setEditorHoverStyle(styleId = null) {
  if (state.editorHoverStyleId === styleId) return;
  state.editorHoverStyleId = styleId;
  renderStylePreview();
}

function createPageDivider(pageNumber) {
  const marker = document.createElement("div");
  marker.className = "page-divider";
  marker.contentEditable = "false";
  marker.dataset.pageDivider = "true";
  marker.setAttribute("role", "separator");
  marker.setAttribute("aria-label", `Page ${pageNumber} boundary`);
  marker.title = `Page ${pageNumber} boundary`;
  return marker;
}

function readEditorRuns() {
  const runs = [];
  const walker = document.createTreeWalker(editor, NodeFilter.SHOW_TEXT);
  let offset = 0;
  while (walker.nextNode()) {
    const node = walker.currentNode;
    const parent = node.parentElement?.closest("span[data-style-id]");
    if (parent && node.length) {
      const run = {
        start: offset,
        end: offset + node.length,
        id: parent.dataset.styleId,
        font: parent.dataset.font,
        size: Number(parent.dataset.size),
        bold: parent.dataset.bold === "true",
        italic: parent.dataset.italic === "true",
        ...(Number.isFinite(Number(parent.dataset.page)) ? { page: Number(parent.dataset.page) } : {}),
        ...(Number.isFinite(Number(parent.dataset.top)) ? { top: Number(parent.dataset.top) } : {}),
        ...(Number.isFinite(Number(parent.dataset.bottom)) ? { bottom: Number(parent.dataset.bottom) } : {}),
        ...(Number.isFinite(Number(parent.dataset.pageHeight)) ? { pageHeight: Number(parent.dataset.pageHeight) } : {}),
      };
      const previous = runs[runs.length - 1];
      if (
        previous
        && previous.end === run.start
        && previous.id === run.id
        && previous.page === run.page
        && previous.pageHeight === run.pageHeight
        && (!Number.isFinite(previous.top) || !Number.isFinite(run.top) || Math.abs(previous.top - run.top) <= 3)
        && (!Number.isFinite(previous.bottom) || !Number.isFinite(run.bottom) || Math.abs(previous.bottom - run.bottom) <= 3)
      ) {
        previous.end = run.end;
        if (Number.isFinite(run.top)) previous.top = Number.isFinite(previous.top) ? Math.min(previous.top, run.top) : run.top;
        if (Number.isFinite(run.bottom)) previous.bottom = Number.isFinite(previous.bottom) ? Math.max(previous.bottom, run.bottom) : run.bottom;
      } else {
        runs.push(run);
      }
    }
    offset += node.length;
  }
  return runs;
}

function readEditorPageBreaks() {
  const pageBreaks = [];
  let offset = 0;
  function visit(node) {
    if (node.nodeType === Node.TEXT_NODE) {
      offset += node.length;
      return;
    }
    if (node.nodeType !== Node.ELEMENT_NODE) return;
    if (node.hasAttribute("data-page-divider")) {
      pageBreaks.push(offset);
      return;
    }
    node.childNodes.forEach(visit);
  }
  editor.childNodes.forEach(visit);
  return pageBreaks;
}

async function syncCurrentSection() {
  if (!state.totalPages) return;
  const sectionIndex = state.sectionIndex;
  const revision = state.editorRevision;
  const hadEdits = state.hasEdits;
  await window.pywebview.api.update_section(
    sectionIndex,
    editorText(),
    readEditorRuns(),
    readEditorPageBreaks(),
  );
  if (hadEdits) state.editedSections.add(sectionIndex);
  if (sectionIndex === state.sectionIndex && revision === state.editorRevision) {
    state.hasEdits = false;
  }
}

function updateSectionControls() {
  const previous = $("#section-previous");
  const next = $("#section-next");
  const range = $("#section-range");
  const hasSections = state.sectionCount > 0;
  previous.disabled = !hasSections || state.sectionIndex === 0;
  next.disabled = !hasSections || state.sectionIndex >= state.sectionCount - 1;
  range.textContent = hasSections
    ? `Pages ${state.sectionIndex * state.pagesPerSection + 1}–${Math.min((state.sectionIndex + 1) * state.pagesPerSection, state.totalPages)} of ${state.totalPages}`
    : state.documentLoaded ? "0 pages remaining" : "No PDF loaded";
}

async function loadSection(sectionIndex) {
  if (sectionIndex < 0 || sectionIndex >= state.sectionCount) return false;
  if (sectionIndex === state.sectionIndex) return true;
  try {
    await syncCurrentSection();
    const result = await window.pywebview.api.get_section(sectionIndex);
    showSection(result);
    scheduleSessionPersist();
    return state.sectionIndex === sectionIndex;
  } catch (error) {
    notify(error.message || String(error), true);
    return false;
  }
}

function showSection(result) {
  const sectionChanged = state.totalPages && result.sectionIndex !== state.sectionIndex;
  if (sectionChanged) {
    state.findMatch = null;
    clearFindMatchHighlight();
    state.sectionUndo.set(state.sectionIndex, state.undo);
    state.sectionRedo.set(state.sectionIndex, state.redo);
    state.undo = state.sectionUndo.get(result.sectionIndex) || [];
    state.redo = state.sectionRedo.get(result.sectionIndex) || [];
  }
  state.sectionIndex = result.sectionIndex;
  state.sectionCount = result.sectionCount;
  state.totalPages = result.totalPages;
  state.pagesPerSection = result.pagesPerSection;
  state.pageStart = Number(result.pageStart) || 0;
  state.previewPage = result.previewPage || null;
  state.quickStyleIds = [];
  state.quickFilterSticky = false;
  renderStyledText(result.text, result.runs, result.pageBreaks, result.pageStart);
  state.lastValue = editorSnapshot();
  state.hasEdits = false;
  state.cursors = [];
  updateCursorStatus();
  updateSectionControls();
  setSelection(0);
  updateWordCount();
  updateFontStatus();
  renderTrimPreview();
}

function renderTrimPreview() {
  const page = $("#trim-preview-page");
  const textLayer = $("#trim-preview-text");
  const preview = state.previewPage;
  const pageNumber = $("#preview-page-number");
  const pageCount = $("#preview-page-count");
  const header = Math.max(0, Number($("#header-height").value) || 0);
  const footer = Math.max(0, Number($("#footer-height").value) || 0);
  pageNumber.max = String(state.totalPages);
  pageCount.textContent = String(state.totalPages);
  if (preview) pageNumber.value = String(preview.pageNumber);
  else if (!state.totalPages) pageNumber.value = "1";
  $("#preview-page-previous").disabled =
    !preview || state.previewPageLoading || preview.pageNumber <= 1;
  $("#preview-page-next").disabled =
    !preview || state.previewPageLoading || preview.pageNumber >= state.totalPages;
  pageNumber.disabled = !state.totalPages || state.previewPageLoading;
  $("#trim-preview-caption").textContent = preview
    ? `Page ${preview.pageNumber} · blue removes the top margin · red removes the bottom margin`
    : "Open a PDF to preview the page trim lines.";
  page.classList.toggle("has-preview", Boolean(preview));
  textLayer.replaceChildren();
  if (!preview) return;

  const width = Number(preview.width) || 1;
  const height = Number(preview.height) || 1;
  page.style.aspectRatio = `${width} / ${height}`;
  const scale = page.clientWidth / width;
  if (!scale) return;
  for (const char of preview.chars || []) {
    const glyph = document.createElement("span");
    glyph.textContent = char.text;
    glyph.style.left = `${Number(char.x0) * scale}px`;
    glyph.style.top = `${Number(char.top) * scale}px`;
    glyph.style.fontSize = `${Math.max(1, Number(char.size) * scale)}px`;
    if (char.bold) glyph.style.fontWeight = "700";
    if (char.italic) glyph.style.fontStyle = "italic";
    textLayer.append(glyph);
  }
  const headerGuide = $("#trim-guide-header");
  const footerGuide = $("#trim-guide-footer");
  headerGuide.style.top = `${Math.min(height, header) * scale}px`;
  footerGuide.style.top = `${Math.max(0, height - footer) * scale}px`;
  headerGuide.querySelector("span").textContent = `HEADER · ${header} pt`;
  footerGuide.querySelector("span").textContent = `FOOTER · ${footer} pt`;
}

async function loadPreviewPage(pageNumber) {
  if (!Number.isInteger(pageNumber) || pageNumber < 1 || pageNumber > state.totalPages) return;
  if (state.previewPageLoading && state.previewPageTarget === pageNumber) return;
  if (!state.previewPageLoading && state.previewPage?.pageNumber === pageNumber) return;
  const requestId = ++state.previewPageRequestId;
  state.previewPageTarget = pageNumber;
  state.previewPageLoading = true;
  renderTrimPreview();
  try {
    const result = await window.pywebview.api.get_page_preview(pageNumber);
    if (requestId !== state.previewPageRequestId) return;
    state.previewPage = result;
    scheduleSessionPersist();
  } catch (error) {
    if (requestId === state.previewPageRequestId) notify(error.message || String(error), true);
  } finally {
    if (requestId === state.previewPageRequestId) {
      state.previewPageLoading = false;
      state.previewPageTarget = null;
      renderTrimPreview();
    }
  }
}

async function discardEmptySection() {
  state.discardingSection = true;
  editor.contentEditable = "false";
  try {
    const result = await window.pywebview.api.discard_section(state.sectionIndex);
    state.undo = [];
    state.redo = [];
    state.sectionUndo.clear();
    state.sectionRedo.clear();
    state.editedSections.clear();
    state.styles = result.styles || [];
    renderStyles();
    if (result.totalPages > 0) {
      showSection(result);
      notify("Empty section discarded. Showing the next pages.");
    } else {
      state.sectionIndex = 0;
      state.sectionCount = 0;
      state.totalPages = 0;
      state.pagesPerSection = result.pagesPerSection;
      state.hasEdits = false;
      state.lastValue = "";
      state.cursors = [];
      renderStyledText("", [], [], 0);
      updateCursorStatus();
      updateSectionControls();
      updateWordCount();
      updateFontStatus();
      notify("All pages have been discarded.");
    }
  } catch (error) {
    notify(error.message || String(error), true);
  } finally {
    state.discardingSection = false;
    editor.contentEditable = "true";
  }
}

function pointAtOffset(offset) {
  const walker = document.createTreeWalker(editor, NodeFilter.SHOW_TEXT);
  let remaining = Math.max(0, offset);
  let last = null;
  while (walker.nextNode()) {
    const node = walker.currentNode;
    last = node;
    if (remaining < node.length) return { node, offset: remaining };
    remaining -= node.length;
    if (remaining === 0 && walker.nextNode()) return { node: walker.currentNode, offset: 0 };
  }
  if (last) return { node: last, offset: last.length };
  const node = document.createTextNode("");
  editor.append(node);
  return { node, offset: 0 };
}

function offsetAtPoint(node, offset) {
  const range = document.createRange();
  range.selectNodeContents(editor);
  try {
    range.setEnd(node, offset);
  } catch {
    return 0;
  }
  return range.toString().length;
}

function selectionOffsets() {
  const selection = window.getSelection();
  if (!selection || !selection.rangeCount || !editor.contains(selection.anchorNode)) {
    return { ...state.editorSelection };
  }
  const range = selection.getRangeAt(0);
  const start = offsetAtPoint(range.startContainer, range.startOffset);
  const end = offsetAtPoint(range.endContainer, range.endOffset);
  return { start: Math.min(start, end), end: Math.max(start, end) };
}

function updateReadingCursor() {
  const selection = window.getSelection();
  if (!selection || !selection.rangeCount || !editor.contains(selection.anchorNode)) return;
  const { start, end } = selectionOffsets();
  state.editorSelection = { start, end };
  state.cursorOffset = offsetAtPoint(selection.anchorNode, selection.anchorOffset);
}

function setSelection(start, end = start, focusEditor = true) {
  const length = editorText().length;
  const selectionStart = Math.min(length, Math.max(0, start));
  const selectionEnd = Math.min(length, Math.max(0, end));
  const first = pointAtOffset(selectionStart);
  const last = pointAtOffset(selectionEnd);
  const range = document.createRange();
  range.setStart(first.node, first.offset);
  range.setEnd(last.node, last.offset);
  const selection = window.getSelection();
  selection.removeAllRanges();
  selection.addRange(range);
  if (focusEditor) editor.focus();
  state.editorSelection = { start: selectionStart, end: selectionEnd };
  state.cursorOffset = selectionStart;
}

function scrollEditorToSelection() {
  const selection = window.getSelection();
  if (!selection?.rangeCount || !editor.contains(selection.anchorNode)) return;
  const range = selection.getRangeAt(0);
  const lineRect = [...range.getClientRects()].find((rect) => rect.height > 0)
    || range.getBoundingClientRect();
  if (!lineRect.height) return;
  const editorRect = editor.getBoundingClientRect();
  const targetTop = editor.scrollTop
    + lineRect.top
    - editorRect.top
    - (editor.clientHeight - lineRect.height) / 2;
  editor.scrollTo({ top: Math.max(0, targetTop), behavior: "smooth" });
}

function clearFindMatchHighlight() {
  editor.classList.remove("find-match-active");
  if (globalThis.CSS?.highlights) CSS.highlights.delete("audiobooker-find-match");
}

function renderFindMatchHighlight() {
  const match = state.findMatch;
  const isActiveMatch = Boolean(
    match && match.sectionIndex === state.sectionIndex && match.end > match.start,
  );
  editor.classList.toggle("find-match-active", isActiveMatch);
  if (!globalThis.CSS?.highlights || typeof Highlight === "undefined") return;
  if (!isActiveMatch) {
    CSS.highlights.delete("audiobooker-find-match");
    return;
  }
  const start = pointAtOffset(match.start);
  const end = pointAtOffset(match.end);
  const range = document.createRange();
  range.setStart(start.node, start.offset);
  range.setEnd(end.node, end.offset);
  CSS.highlights.set("audiobooker-find-match", new Highlight(range));
}

function cutEditorAtCursor(direction) {
  const text = editorText();
  const cursor = Math.max(0, Math.min(
    text.length,
    state.cutCursorOffset ?? state.cursorOffset,
  ));
  state.cutCursorOffset = null;
  const start = direction === "before" ? 0 : cursor;
  const end = direction === "before" ? cursor : text.length;
  if (start === end) return;
  replaceTextRange(start, end, "");
  const nextCursor = direction === "before" ? 0 : start;
  setSelection(nextCursor);
  editor.dispatchEvent(new InputEvent("input", {
    bubbles: true,
    inputType: "deleteByCut",
  }));
}

function replaceTextRange(start, end, replacement) {
  const previousBreaks = readEditorPageBreaks();
  editor.querySelectorAll("[data-page-divider]").forEach((marker) => marker.remove());
  const first = pointAtOffset(start);
  const last = pointAtOffset(end);
  const range = document.createRange();
  range.setStart(first.node, first.offset);
  range.setEnd(last.node, last.offset);
  range.deleteContents();
  const inserted = document.createTextNode(replacement);
  range.insertNode(inserted);
  const caret = document.createRange();
  caret.setStart(inserted, inserted.length);
  caret.collapse(true);
  const selection = window.getSelection();
  selection.removeAllRanges();
  selection.addRange(caret);
  const shift = replacement.length - (end - start);
  const updatedBreaks = previousBreaks.map((offset) => {
    if (offset <= start) return offset;
    if (offset >= end) return offset + shift;
    return start + replacement.length;
  });
  updatedBreaks.forEach((offset, index) => {
    const point = pointAtOffset(offset);
    const markerRange = document.createRange();
    markerRange.setStart(point.node, point.offset);
    markerRange.collapse(true);
    markerRange.insertNode(createPageDivider(state.sectionIndex * state.pagesPerSection + index + 1));
  });
}

function updateFontStatus(buttonStyleIds = null) {
  const text = editorText();
  if (!text.length) {
    $("#font-status").textContent = "Select text or place the cursor to inspect its PDF font style.";
    updateStyleFilterButton(buttonStyleIds || (state.quickFilterSticky ? state.quickStyleIds : []));
    return;
  }
  const { start, end } = selectionOffsets();
  const selected = [...editor.querySelectorAll("span[data-style-id]")].filter((span) => {
    const spanStart = offsetAtPoint(span, 0);
    const spanEnd = spanStart + span.textContent.length;
    return start === end
      ? (start >= spanStart && start < spanEnd) || (start === text.length && end === spanEnd)
      : spanEnd > start && spanStart < end;
  });
  const unique = new Map();
  selected.forEach((span) => {
    unique.set(span.dataset.styleId, {
      id: span.dataset.styleId,
      font: span.dataset.font,
      size: Number(span.dataset.size),
      bold: span.dataset.bold === "true",
      italic: span.dataset.italic === "true",
    });
  });
  const styleLabels = new Set();
  unique.forEach((fontStyle) => {
    const style = [
      fontStyle.font,
      `${fontStyle.size.toFixed(1)} pt`,
      fontStyle.bold ? "Bold" : "",
      fontStyle.italic ? "Italic" : "",
    ].filter(Boolean).join(" · ");
    styleLabels.add(style);
  });
  $("#font-status").textContent = unique.size
    ? `PDF font style: ${[...styleLabels].join("  /  ")}`
    : "Unstyled text (not extracted from a PDF).";
  const filterButtonStyles = buttonStyleIds
    || (state.quickFilterSticky ? state.quickStyleIds : [...unique.keys()]);
  updateStyleFilterButton(filterButtonStyles);
}

function updateStyleFilterButton(styleIds = []) {
  const button = $("#filter-current-style");
  // A missing/empty style selection is valid: trim filters do not depend on fonts.
  const ids = Array.isArray(styleIds) ? styleIds : [];
  state.currentButtonStyleIds = [...ids];
  const allEnabled = ids.length > 0 && ids.every((id) => state.selectedStyles.has(id));
  button.disabled = !ids.length || !state.styles.length;
  button.setAttribute("aria-pressed", String(allEnabled));
  button.textContent = allEnabled
    ? "Style filtered"
    : ids.length > 1 ? `Filter ${ids.length} styles` : "Filter this style";
}

function updateWorkspaceThumbnail() {
  const image = $("#workspace-thumbnail");
  const title = $("#workspace-title-text");
  const button = $("#workspace-thumbnail-button");
  const showThumbnail = Boolean(state.videoThumbnail) && state.activePage !== "pronunciation";
  image.classList.toggle("hidden", !showThumbnail);
  if (title) title.classList.toggle("hidden", showThumbnail);
  image.src = showThumbnail ? state.videoThumbnail : "";
  button.title = showThumbnail ? "Click to choose a different video thumbnail" : "Choose a video thumbnail";
}

async function chooseVideoThumbnail() {
  try {
    const result = await window.pywebview.api.choose_video_thumbnail();
    if (result.cancelled) return false;
    state.videoThumbnail = result.thumbnail;
    updateWorkspaceThumbnail();
    return true;
  } catch (error) {
    notify(error.message || String(error), true);
    return false;
  }
}

function setWorkspaceMode(mode) {
  state.workspaceMode = mode;
  state.activePage = mode;
  const workspace = $("#workspace-layout");
  workspace.classList.remove("hidden");
  workspace.dataset.mode = mode;
  $("#page-pronunciation").classList.remove("active");
  $("#workspace-mode").classList.remove("hidden");
  document.querySelectorAll("[data-workspace-mode]").forEach((button) => {
    button.setAttribute("aria-pressed", String(button.dataset.workspaceMode === mode));
  });
  document.querySelectorAll(".nav-item").forEach((button) => {
    button.classList.toggle(
      "active",
      mode === "split" ? ["editor", "filters"].includes(button.dataset.page) : button.dataset.page === mode,
    );
  });
  const titles = {
    editor: ["YOUR WORKSPACE", "Text editor"],
    split: ["YOUR WORKSPACE", "Editor & filters"],
    filters: ["PDF PROCESSING", "Filters"],
  };
  const eyebrow = $("#page-eyebrow");
  const pageTitle = $("#page-title");
  if (eyebrow) eyebrow.textContent = titles[mode][0];
  if (pageTitle) pageTitle.textContent = titles[mode][1];
  updateWorkspaceThumbnail();
  renderTrimPreview();
}

function navigate(page) {
  if (page === "pronunciation") {
    state.activePage = page;
    $("#workspace-layout").classList.add("hidden");
    $("#workspace-mode").classList.add("hidden");
    $("#page-pronunciation").classList.add("active");
    document.querySelectorAll(".nav-item").forEach((item) => {
      item.classList.toggle("active", item.dataset.page === "pronunciation");
    });
    const eyebrow = $("#page-eyebrow");
    const pageTitle = $("#page-title");
    if (eyebrow) eyebrow.textContent = "VOICE SETTINGS";
    if (pageTitle) pageTitle.textContent = "Pronunciation";
    updateWorkspaceThumbnail();
    return;
  }
  setWorkspaceMode(page);
}

function renderStyles() {
  const list = $("#style-list");
  $("#styles-help").textContent = state.styles.length
    ? `${state.styles.length} font styles found · ${state.styles.reduce((sum, item) => sum + item.count, 0).toLocaleString()} characters`
    : "Load a PDF to discover its fonts and sizes.";
  if (!state.styles.length) {
    list.innerHTML = '<div class="empty-state">Font styles from your PDF will appear here.</div>';
    return;
  }
  list.innerHTML = state.styles.map((style) => `
    <label class="style-row">
      <input type="checkbox" class="style-checkbox" value="${escapeHtml(style.id)}" ${state.selectedStyles.has(style.id) ? "checked" : ""}>
      <span class="font-name" title="${escapeHtml(style.font)}">${escapeHtml(style.font)}</span>
      <span class="font-size">${Number(style.size).toFixed(1)} pt</span>
      <span class="font-count">${style.count.toLocaleString()} chars</span>
    </label>`).join("");
}

function renderPronunciations() {
  $("#pronunciation-count").textContent = `${state.pronunciations.length} ${state.pronunciations.length === 1 ? "entry" : "entries"}`;
  $("#toggle-all").textContent = state.pronunciations.length && state.pronunciations.every((item) => item.activated) ? "Disable all" : "Enable all";
  $("#pronunciation-list").innerHTML = state.pronunciations.map((item, index) => `
    <div class="pron-row" data-index="${index}">
      <input type="checkbox" class="pron-active" aria-label="Enable pronunciation" ${item.activated ? "checked" : ""}>
      <input type="text" class="pron-keyword" aria-label="Word, phrase, or regex pattern" placeholder="Word, phrase, or pattern" value="${escapeHtml(item.keyword)}">
      <input type="text" class="pron-spoken" aria-label="Spoken as" placeholder="Spoken as (blank removes match)" value="${escapeHtml(item.pronounce)}">
      <label class="pron-regex-toggle"><input type="checkbox" class="pron-regex" aria-label="Use regular expression" ${item.regex ? "checked" : ""}> Regex</label>
      <button class="delete-row" title="Remove pronunciation" aria-label="Remove pronunciation">×</button>
    </div>`).join("");
}

function readPronunciationsFromForm() {
  return [...document.querySelectorAll(".pron-row")].map((row) => ({
    keyword: $(".pron-keyword", row).value,
    pronounce: $(".pron-spoken", row).value,
    activated: $(".pron-active", row).checked,
    regex: $(".pron-regex", row).checked,
  }));
}

function filterOptions() {
  return {
    headerHeight: Number($("#header-height").value) || 0,
    footerHeight: Number($("#footer-height").value) || 0,
    styleMode: $("#style-mode").value,
    selectedStyles: [...state.selectedStyles],
  };
}

function restoreFilterOptions(options) {
  $("#header-height").value = String(options.headerHeight ?? 0);
  $("#footer-height").value = String(options.footerHeight ?? 0);
  $("#style-mode").value = options.styleMode === "include" ? "include" : "exclude";
  state.selectedStyles = new Set(options.selectedStyles || []);
  renderStyles();
  renderTrimPreview();
}

function sessionSnapshot() {
  const selection = window.getSelection();
  const hasEditorSelection = selection?.rangeCount && editor.contains(selection.anchorNode);
  const savedSelection = hasEditorSelection
    ? selectionOffsets()
    : { start: state.cursorOffset, end: state.cursorOffset };
  return {
    ui: {
      theme: document.documentElement.dataset.theme || "dark",
      voice: $("#voice-select").value,
      rate: Number($("#rate-slider").value),
      pitch: Number($("#pitch-slider").value),
      workspaceMode: state.workspaceMode,
      activePage: state.activePage,
      sectionIndex: state.sectionIndex,
      previewPageNumber: state.previewPage?.pageNumber || 1,
      cursorOffset: state.cursorOffset,
      selectionStart: savedSelection.start,
      selectionEnd: savedSelection.end,
      filterOptions: filterOptions(),
      pronunciations: readPronunciationsFromForm(),
    },
    currentDocument: {
      text: editorText(),
      runs: readEditorRuns(),
      pageBreaks: readEditorPageBreaks(),
    },
  };
}

function persistSessionState() {
  if (state.restoringSession || !window.pywebview?.api) return Promise.resolve();
  const snapshot = sessionSnapshot();
  const operation = sessionPersistChain.then(() =>
    window.pywebview.api.persist_session_state(snapshot),
  );
  sessionPersistChain = operation.catch(() => {});
  return operation;
}

function scheduleSessionPersist() {
  if (state.restoringSession) return;
  clearTimeout(sessionPersistTimer);
  sessionPersistTimer = setTimeout(() => {
    void persistSessionState().catch((error) => notify(error.message || String(error), true));
  }, 350);
}

function flushSessionPersist() {
  clearTimeout(sessionPersistTimer);
  void persistSessionState().catch((error) => notify(error.message || String(error), true));
}

function restoreSessionState(saved) {
  if (!saved) return;
  state.restoringSession = true;
  try {
    const ui = saved.ui || {};
    state.preferredVoice = ui.voice || "";
    $("#rate-slider").value = String(ui.rate ?? 1);
    $("#pitch-slider").value = String(ui.pitch ?? 1);
    $("#rate-value").textContent = `${Number($("#rate-slider").value).toFixed(1)}×`;
    $("#pitch-value").textContent = `${Number($("#pitch-slider").value).toFixed(1)}×`;
    const filters = ui.filterOptions || {};
    $("#header-height").value = String(filters.headerHeight ?? 0);
    $("#footer-height").value = String(filters.footerHeight ?? 0);
    $("#style-mode").value = filters.styleMode === "include" ? "include" : "exclude";
    state.selectedStyles = new Set(
      Array.isArray(filters.selectedStyles) ? filters.selectedStyles : [],
    );
    if (Array.isArray(ui.pronunciations)) {
      state.pronunciations = ui.pronunciations;
      renderPronunciations();
    }

    if (saved.document) {
      state.documentLoaded = true;
      state.styles = saved.styles || [];
      state.undo = [];
      state.redo = [];
      state.sectionUndo.clear();
      state.sectionRedo.clear();
      state.editedSections.clear();
      renderStyles();
      showSection(saved.document);
      $("#file-name").textContent = saved.name || "Untitled document";
      $("#file-icon").textContent = "PDF";
      $("#file-icon").classList.remove("text-file");
    } else {
      const plain = saved.plainDocument || {};
      state.documentLoaded = false;
      state.sectionIndex = 0;
      state.sectionCount = 0;
      state.totalPages = 0;
      state.styles = [];
      state.selectedStyles.clear();
      renderStyles();
      renderStyledText(plain.text || "", plain.runs || [], plain.pageBreaks || [], 0);
      state.lastValue = editorSnapshot();
      state.hasEdits = false;
      updateSectionControls();
      updateWordCount();
      updateFontStatus();
      $("#file-name").textContent = saved.name || "Untitled document";
      $("#file-icon").textContent = "TXT";
      $("#file-icon").classList.add("text-file");
    }
    applyTheme(ui.theme || document.documentElement.dataset.theme || "dark");
    const mode = ["editor", "split", "filters"].includes(ui.workspaceMode)
      ? ui.workspaceMode
      : "editor";
    setWorkspaceMode(mode);
    if (Number.isInteger(ui.cursorOffset)) state.cursorOffset = ui.cursorOffset;
    if (["editor", "split"].includes(mode)) {
      const selectionStart = Number.isInteger(ui.selectionStart) ? ui.selectionStart : state.cursorOffset;
      const selectionEnd = Number.isInteger(ui.selectionEnd) ? ui.selectionEnd : selectionStart;
      setSelection(selectionStart, selectionEnd);
      state.cursorOffset = selectionStart;
    }
    if (ui.activePage === "pronunciation") navigate("pronunciation");
    if (saved.document && Number.isInteger(Number(ui.previewPageNumber))) {
      loadPreviewPage(Number(ui.previewPageNumber));
    }
  } finally {
    state.restoringSession = false;
  }
}

async function saveFilterProfile() {
  try {
    const result = await window.pywebview.api.save_filter_profile(filterOptions());
    if (!result.cancelled) notify(`Filters saved to ${result.path}`);
  } catch (error) {
    notify(error.message || String(error), true);
  }
}

async function loadFilterProfile() {
  try {
    const result = await window.pywebview.api.load_filter_profile();
    if (result.cancelled) return;
    $("#header-height").value = String(result.headerHeight);
    $("#footer-height").value = String(result.footerHeight);
    $("#style-mode").value = result.styleMode;
    state.selectedStyles = new Set(result.selectedStyles);
    renderStyles();
    renderTrimPreview();
    scheduleSessionPersist();
    notify("Filter settings loaded. Apply filters to update the text.");
  } catch (error) {
    notify(error.message || String(error), true);
  }
}

function setPdfLoading(progress, stage) {
  const percent = Math.max(0, Math.min(100, Math.floor(progress)));
  $("#pdf-loading-title").textContent = stage === "Choose a PDF" ? "Choose a PDF…" : "Opening PDF";
  $("#pdf-loading-detail").textContent = stage;
  $("#pdf-loading-progress").style.width = `${percent}%`;
  $("#pdf-loading-percent").textContent = `${percent}%`;
  $(".operation-progress").setAttribute("aria-valuenow", String(percent));
  ["#open-pdf", "#filters-open-pdf"].forEach((selector) => {
    const button = $(selector);
    if (!button.dataset.originalHtml) button.dataset.originalHtml = button.innerHTML;
    button.disabled = true;
    button.classList.add("is-loading");
    button.setAttribute("aria-busy", "true");
    button.innerHTML = `<span class="button-loading-spinner" aria-hidden="true"></span>${percent ? `Opening PDF ${percent}%` : "Opening PDF…"}`;
  });
}

function finishPdfLoading() {
  const overlay = $("#pdf-loading-overlay");
  overlay.classList.add("hidden");
  overlay.setAttribute("aria-hidden", "true");
  ["#open-pdf", "#filters-open-pdf"].forEach((selector) => {
    const button = $(selector);
    if (button.dataset.originalHtml) {
      button.innerHTML = button.dataset.originalHtml;
      delete button.dataset.originalHtml;
    }
    button.disabled = false;
    button.classList.remove("is-loading");
    button.setAttribute("aria-busy", "false");
  });
}

async function openPdf() {
  const overlay = $("#pdf-loading-overlay");
  overlay.classList.remove("hidden");
  overlay.setAttribute("aria-hidden", "false");
  setPdfLoading(0, "Choose a PDF");
  try {
    await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    const started = await window.pywebview.api.start_open_pdf();
    if (started.cancelled) return;
    let status;
    do {
      status = await window.pywebview.api.get_pdf_open_progress(started.token);
      setPdfLoading(status.progress, status.stage);
      if (!status.done) await delay(150);
    } while (!status.done);
    if (status.error) throw new Error(status.error);
    const result = status.result;
    if (!result) throw new Error("The PDF could not be loaded.");
    state.documentLoaded = true;
    state.styles = result.styles;
    state.selectedStyles.clear();
    state.quickStyleIds = [];
    state.quickFilterSticky = false;
    $("#style-mode").value = "exclude";
    state.undo = [];
    state.redo = [];
    state.sectionUndo.clear();
    state.sectionRedo.clear();
    state.editedSections.clear();
    state.hasEdits = false;
    showSection(result);
    $("#file-name").textContent = result.name;
    $("#file-icon").textContent = "PDF";
    $("#file-icon").classList.remove("text-file");
    renderStyles();
    notify(`Loaded ${result.name}`);
    scheduleSessionPersist();
  } catch (error) {
    notify(error.message || String(error), true);
  } finally {
    finishPdfLoading();
  }
}

async function applyFilters(quickStyleIds = null) {
  if (quickStyleIds === null) {
    state.quickStyleIds = [];
    state.quickFilterSticky = false;
  }
  try {
    await syncCurrentSection();
    const result = await window.pywebview.api.apply_filters(filterOptions(), state.sectionIndex);
    state.editedSections.clear();
    state.sectionUndo.clear();
    state.sectionRedo.clear();
    state.undo = state.undo.filter((action) => action?.type === "filter");
    state.redo = [];
    state.undo.push({ type: "filter" });
    if (state.undo.length > 100) state.undo.shift();
    state.hasEdits = false;
    showSection(result);
    if (result.filterOptions) restoreFilterOptions(result.filterOptions);
    updateFontStatus(quickStyleIds);
    scheduleSessionPersist();
    notify("PDF filters applied.");
    return true;
  } catch (error) {
    notify(error.message || String(error), true);
    return false;
  }
}

async function toggleCurrentStyleFilter() {
  const { start, end } = selectionOffsets();
  const selectedIds = [...new Set([...editor.querySelectorAll("span[data-style-id]")].filter((span) => {
    const spanStart = offsetAtPoint(span, 0);
    const spanEnd = spanStart + span.textContent.length;
    return start === end
      ? (start >= spanStart && start < spanEnd) || (start === editorText().length && end === spanEnd)
      : spanEnd > start && spanStart < end;
  }).map((span) => span.dataset.styleId))];
  const ids = state.quickFilterSticky && state.quickStyleIds.length ? state.quickStyleIds : selectedIds;
  if (!ids.length || !state.styles.length) return;
  const previousOptions = filterOptions();
  const enableFilter = !ids.every((id) => state.selectedStyles.has(id));
  if (enableFilter && $("#style-mode").value === "include") {
    state.selectedStyles.clear();
    $("#style-mode").value = "exclude";
  }
  ids.forEach((id) => enableFilter ? state.selectedStyles.add(id) : state.selectedStyles.delete(id));
  renderStyles();
  updateStyleFilterButton(ids);
  const applied = await applyFilters(ids);
  if (!applied) {
    restoreFilterOptions(previousOptions);
    renderStyles();
    updateStyleFilterButton(ids);
    return;
  }
  state.quickStyleIds = ids;
  state.quickFilterSticky = enableFilter;
  updateFontStatus(ids);
  notify(enableFilter ? "Selected PDF font style filtered out." : "Selected PDF font style restored.");
}

function setFindPanel(replace) {
  updateReadingCursor();
  const panelWasOpen = !$("#find-panel").classList.contains("hidden");
  const { start, end } = state.editorSelection;
  const selectedText = !panelWasOpen && start !== end ? editorText().slice(start, end) : "";
  $("#find-panel").classList.remove("hidden");
  $("#replace-input").classList.toggle("hidden", !replace);
  $("#replace-one").classList.toggle("hidden", !replace);
  $("#replace-all").classList.toggle("hidden", !replace);
  if (selectedText) $("#find-input").value = selectedText;
  $("#find-input").focus();
  $("#find-input").select();
  $("#find-status").textContent = selectedText
    ? "Selected text ready to search across the document."
    : "Find text across the entire document. Enter: next match · Shift+Enter: previous match · Escape: close.";
}

async function findMatches() {
  const query = $("#find-input").value;
  if (!query) return [];
  try {
    const regex = $("#regex-toggle").checked;
    const flags = `${regex ? "gm" : "g"}${$("#match-case-toggle").checked ? "" : "i"}`;
    if (state.totalPages) {
      const result = await window.pywebview.api.find_document(
        query,
        regex,
        $("#match-case-toggle").checked,
      );
      return result.matches;
    }
    const expression = new RegExp(regex ? query : query.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), flags);
    return [...editorText().matchAll(expression)].map((match) => ({ sectionIndex: state.sectionIndex, start: match.index, end: match.index + match[0].length, text: match[0] }));
  } catch (error) {
    $("#find-status").textContent = `Invalid regular expression: ${error.message}`;
    return null;
  }
}

async function findNext() {
  const matches = await findMatches();
  if (matches === null) return;
  if (!matches.length) {
    state.findMatch = null;
    clearFindMatchHighlight();
    $("#find-status").textContent = "No matches";
    return false;
  }
  const { end } = selectionOffsets();
  const next = matches.find((match) => match.sectionIndex === state.sectionIndex && match.start >= end)
    || matches.find((match) => match.sectionIndex > state.sectionIndex)
    || matches[0];
  if (next.sectionIndex !== state.sectionIndex && !await loadSection(next.sectionIndex)) return;
  state.findMatch = next;
  setSelection(next.start, next.end, false);
  scrollEditorToSelection();
  renderFindMatchHighlight();
  $("#find-input").focus();
  updateFontStatus();
  $("#find-status").textContent = `Match ${matches.indexOf(next) + 1} of ${matches.length}`;
  return true;
}

async function findPrevious() {
  const matches = await findMatches();
  if (matches === null) return;
  if (!matches.length) {
    state.findMatch = null;
    clearFindMatchHighlight();
    $("#find-status").textContent = "No matches";
    return false;
  }
  const { start } = selectionOffsets();
  const previous = [...matches].reverse().find(
    (match) => match.sectionIndex === state.sectionIndex && match.end <= start,
  ) || [...matches].reverse().find((match) => match.sectionIndex < state.sectionIndex)
    || matches[matches.length - 1];
  if (previous.sectionIndex !== state.sectionIndex && !await loadSection(previous.sectionIndex)) return;
  state.findMatch = previous;
  setSelection(previous.start, previous.end, false);
  scrollEditorToSelection();
  renderFindMatchHighlight();
  $("#find-input").focus();
  updateFontStatus();
  $("#find-status").textContent = `Match ${matches.indexOf(previous) + 1} of ${matches.length}`;
  return true;
}

async function replaceCurrent() {
  const matches = await findMatches();
  if (matches === null) return;
  const selection = selectionOffsets();
  const match = matches.find((item) =>
    item.sectionIndex === state.sectionIndex && item.start === selection.start && item.end === selection.end,
  );
  if (!match) return findNext();
  if (state.totalPages) {
    try {
      await syncCurrentSection();
      const result = await window.pywebview.api.replace_document(
        $("#find-input").value,
        $("#replace-input").value,
        $("#regex-toggle").checked,
        state.sectionIndex,
        match.start,
        $("#match-case-toggle").checked,
      );
      result.sections.forEach((sectionIndex) => state.editedSections.add(sectionIndex));
      result.sections.forEach((sectionIndex) => {
        state.sectionUndo.delete(sectionIndex);
        state.sectionRedo.delete(sectionIndex);
      });
      state.undo = [];
      state.redo = [];
      showSection(await window.pywebview.api.get_section(state.sectionIndex));
      setSelection(result.start, result.end, false);
      if (!await findNext()) $("#find-status").textContent = "Replaced one match; no further matches";
    } catch (error) {
      notify(error.message || String(error), true);
    }
    return;
  }
  recordUndo();
  const replacement = $("#replace-input").value;
  replaceTextRange(match.start, match.end, replacement);
  setSelection(match.start, match.start + replacement.length, false);
  state.lastValue = editorSnapshot();
  updateWordCount();
  updateFontStatus();
  if (!await findNext()) $("#find-status").textContent = "Replaced one match; no further matches";
}

async function replaceEveryMatch() {
  const matches = await findMatches();
  if (matches === null) return;
  const query = $("#find-input").value;
  if (!query) return;
  if (state.totalPages) {
    try {
      await syncCurrentSection();
      const result = await window.pywebview.api.replace_document(
        query,
        $("#replace-input").value,
        $("#regex-toggle").checked,
        null,
        null,
        $("#match-case-toggle").checked,
      );
      result.sections.forEach((sectionIndex) => state.editedSections.add(sectionIndex));
      result.sections.forEach((sectionIndex) => {
        state.sectionUndo.delete(sectionIndex);
        state.sectionRedo.delete(sectionIndex);
      });
      state.undo = [];
      state.redo = [];
      if (result.count) showSection(await window.pywebview.api.get_section(state.sectionIndex));
      $("#find-status").textContent = `Replaced ${result.count} match${result.count === 1 ? "" : "es"} across document`;
    } catch (error) {
      $("#find-status").textContent = error.message || String(error);
    }
    return;
  }
  try {
    const regex = $("#regex-toggle").checked;
    const flags = `${regex ? "gm" : "g"}${$("#match-case-toggle").checked ? "" : "i"}`;
    const expression = new RegExp(regex ? query : query.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), flags);
    const replacement = $("#replace-input").value;
    const edits = matches.map((match) => ({ start: match.start, end: match.end, text: match.text, replacement: match.text.replace(expression, replacement) }));
    recordUndo();
    for (const match of [...edits].reverse()) replaceTextRange(match.start, match.end, match.replacement);
    const last = edits.at(-1);
    if (last) setSelection(last.start + last.replacement.length);
    state.lastValue = editorSnapshot();
    updateWordCount();
    updateFontStatus();
    $("#find-status").textContent = `Replaced ${matches.length} match${matches.length === 1 ? "" : "es"}`;
  } catch (error) {
    $("#find-status").textContent = `Invalid regular expression: ${error.message}`;
  }
}

async function saveText(suggestedName = "filtered-text.txt", saveAs = false) {
  try {
    await syncCurrentSection();
    const result = await window.pywebview.api.save_text(
      state.totalPages ? null : editorText(),
      suggestedName,
      saveAs,
    );
    if (!result.cancelled) notify(`Text saved to ${result.path}`);
  } catch (error) {
    notify(error.message || String(error), true);
  }
}

function narrationTextWithSourceOffsets(sourceText) {
  let textPoints = Array.from(sourceText);
  let sourceBoundaries = Array.from({ length: textPoints.length + 1 }, (_, index) => index);
  for (const item of readPronunciationsFromForm()) {
    if (!item.activated || !item.keyword) continue;
    const replacement = Array.from(item.pronounce);
    const textValue = textPoints.join("");
    const utf16Boundaries = [0];
    for (const character of textPoints) {
      utf16Boundaries.push(utf16Boundaries.at(-1) + character.length);
    }
    const codePointIndexAt = (utf16Offset) => {
      let low = 0;
      let high = utf16Boundaries.length - 1;
      while (low < high) {
        const middle = Math.floor((low + high) / 2);
        if (utf16Boundaries[middle] < utf16Offset) low = middle + 1;
        else high = middle;
      }
      return low;
    };
    const outputPoints = [];
    const outputBoundaries = [];
    let cursor = 0;
    const matches = [];
    if (item.regex) {
      const expression = new RegExp(item.keyword, "gu");
      for (const match of textValue.matchAll(expression)) {
        matches.push({ index: match.index, length: match[0].length });
      }
    } else {
      let searchFrom = 0;
      let matchIndex = textValue.indexOf(item.keyword, searchFrom);
      while (matchIndex !== -1) {
        matches.push({ index: matchIndex, length: item.keyword.length });
        searchFrom = matchIndex + item.keyword.length;
        matchIndex = textValue.indexOf(item.keyword, searchFrom);
      }
    }
    const appendOriginal = (start, end) => {
      if (!outputBoundaries.length) outputBoundaries.push(sourceBoundaries[start]);
      for (let index = start; index < end; index += 1) {
        outputPoints.push(textPoints[index]);
        outputBoundaries.push(sourceBoundaries[index + 1]);
      }
    };
    for (const match of matches) {
      const matchStart = codePointIndexAt(match.index);
      const matchEnd = codePointIndexAt(match.index + match.length);
      if (matchStart < cursor) continue;
      appendOriginal(cursor, matchStart);
      const sourceStart = sourceBoundaries[matchStart];
      const sourceEnd = sourceBoundaries[matchEnd];
      if (!outputBoundaries.length) outputBoundaries.push(sourceStart);
      for (let index = 0; index < replacement.length; index += 1) {
        outputPoints.push(replacement[index]);
        outputBoundaries.push(index === replacement.length - 1
          ? sourceEnd
          : Math.round(sourceStart + (sourceEnd - sourceStart) * (index + 1) / replacement.length));
      }
      if (!replacement.length) outputBoundaries[outputBoundaries.length - 1] = sourceEnd;
      cursor = matchEnd;
    }
    appendOriginal(cursor, textPoints.length);
    if (!outputBoundaries.length) outputBoundaries.push(sourceBoundaries.at(-1));
    textPoints = outputPoints;
    sourceBoundaries = outputBoundaries;
  }
  return { text: textPoints.join(""), sourceOffsetMap: sourceBoundaries };
}

function narrationSettings(sourceText) {
  const selected = $("#voice-select");
  const option = selected.selectedOptions[0] || selected.options[0];
  if (!option || !selected.value || option.disabled) {
    throw new Error(option?.dataset.note || "IVONA Ricardo is not available in the configured speech engine.");
  }
  const narration = narrationTextWithSourceOffsets(sourceText);
  return {
    text: narration.text,
    sourceOffsetMap: narration.sourceOffsetMap,
    voice: selected.value,
    rate: Math.round(200 * Number($("#rate-slider").value)),
    pitch: Number($("#pitch-slider").value),
  };
}

function updateAudioExportButton(button, progress, stage, verb) {
  const label = $(".export-button-label", button);
  const percent = Math.max(0, Math.min(100, Math.floor(progress)));
  button.classList.add("is-exporting");
  button.disabled = true;
  button.setAttribute("aria-busy", "true");
  button.setAttribute("aria-valuenow", String(percent));
  button.setAttribute("aria-label", `${stage}: ${percent}%`);
  button.title = stage;
  $(".export-progress-fill", button).style.width = `${percent}%`;
  label.textContent = `${verb}... ${percent}%`;
}

function resetAudioExportButton(button) {
  button.classList.remove("is-exporting");
  button.disabled = false;
  button.setAttribute("aria-busy", "false");
  button.removeAttribute("aria-valuenow");
  button.removeAttribute("aria-label");
  button.removeAttribute("title");
  $(".export-progress-fill", button).style.width = "0%";
  $(".export-button-label", button).innerHTML = button.id === "export-video"
    ? "<span>▣</span> Export MP4"
    : "<span>↓</span> Export MP3";
}

const delay = (milliseconds) => new Promise((resolve) => setTimeout(resolve, milliseconds));

async function exportMedia(mediaType) {
  const isVideo = mediaType === "mp4";
  const button = $(isVideo ? "#export-video" : "#export-audio");
  const verb = isVideo ? "Exporting MP4" : "Exporting MP3";
  if (button.disabled) return;
  updateAudioExportButton(button, 0, "Preparing export", verb);
  try {
    if (isVideo && !state.videoThumbnail) {
      if (!await chooseVideoThumbnail()) return;
    }
    await syncCurrentSection();
    const text = state.totalPages
      ? (await window.pywebview.api.get_document_text()).text
      : editorText();
    if (!text.trim()) return notify(`Add or load text before exporting ${isVideo ? "video" : "audio"}.`, true);
    const settings = narrationSettings(text);
    const started = await window.pywebview.api[
      isVideo ? "start_video_export" : "start_audio_export"
    ](
      settings.text,
      settings.voice,
      settings.rate,
      settings.pitch,
    );
    if (started.cancelled) return;
    let status;
    do {
      status = await window.pywebview.api.get_audio_export_progress(started.token);
      updateAudioExportButton(button, status.progress, status.stage, verb);
      if (!status.done) await delay(200);
    } while (!status.done);
    if (status.error) throw new Error(status.error);
    notify(`${isVideo ? "MP4 video" : "MP3 audio"} saved to ${status.path}`);
    await delay(500);
  } catch (error) {
    notify(error.message || String(error), true);
  } finally {
    resetAudioExportButton(button);
  }
}

const exportAudio = () => exportMedia("mp3");
const exportVideo = () => exportMedia("mp4");

function clearReadingCaret() {
  $("#reading-caret").classList.add("hidden");
  $("#reading-underline-layer").replaceChildren();
  state.readingMap = null;
  state.readingCaretSection = null;
}

function utf16OffsetFromCodePoints(text, codePointOffset) {
  return Array.from(text).slice(0, Math.max(0, codePointOffset)).join("").length;
}

function sentenceBounds(text, offset) {
  const characters = Array.from(text);
  const position = Math.max(0, Math.min(characters.length, offset));
  let start = 0;
  for (let index = 0; index < characters.length; index += 1) {
    if (!".!?…".includes(characters[index])) continue;
    if (characters[index] === "."
      && /\d/.test(characters[index - 1] || "")
      && /\d/.test(characters[index + 1] || "")) continue;
    let end = index + 1;
    while (".!?…".includes(characters[end] || "")) end += 1;
    while (["'", "\"", ")", "]", "}", "”", "’"].includes(characters[end] || "")) end += 1;
    let nextStart = end;
    while (/\s/.test(characters[nextStart] || "")) nextStart += 1;
    if (position <= nextStart) return [start, end];
    start = nextStart;
    index = end - 1;
  }
  return [start, characters.length];
}

function updateReadingProgressUnderline(startOffset, endOffset) {
  const layer = $("#reading-underline-layer");
  layer.replaceChildren();
  const textLength = editorText().length;
  const start = Math.max(0, Math.min(textLength, startOffset));
  const end = Math.max(start, Math.min(textLength, endOffset));
  if (start === end) return;
  const startPoint = pointAtOffset(start);
  const endPoint = pointAtOffset(end);
  const range = document.createRange();
  range.setStart(startPoint.node, startPoint.offset);
  range.setEnd(endPoint.node, endPoint.offset);
  const editorRect = editor.getBoundingClientRect();
  const clip = {
    left: editorRect.left + 1,
    right: editorRect.right - 1,
    top: editorRect.top + 1,
    bottom: editorRect.bottom - 1,
  };
  for (const rect of range.getClientRects()) {
    if (rect.bottom < clip.top || rect.top > clip.bottom
      || rect.right < clip.left || rect.left > clip.right) continue;
    const left = Math.max(clip.left, rect.left);
    const right = Math.min(clip.right, rect.right);
    if (right <= left) continue;
    const underline = document.createElement("span");
    underline.className = "reading-underline";
    underline.style.left = `${left}px`;
    underline.style.top = `${Math.min(clip.bottom - 2, rect.bottom - 1)}px`;
    underline.style.width = `${right - left}px`;
    layer.append(underline);
  }
}

function followReadingPdfPage(section, localOffset) {
  if (!state.totalPages || !state.readingMap?.sectionOffsets.length
    || state.workspaceMode === "editor") return;
  const breaks = section.pageBreaks || [];
  const pageNumber = Math.min(
    state.totalPages,
    section.pageStart + breaks.filter((offset) => offset <= localOffset).length + 1,
  );
  if (state.previewPage?.pageNumber !== pageNumber
    && state.previewPageTarget !== pageNumber) {
    loadPreviewPage(pageNumber);
  }
}

function updateReadingCaret(offset) {
  const marker = $("#reading-caret");
  const map = state.readingMap;
  if (!map || !Number.isFinite(offset)) return;
  const narrationOffset = Math.max(0, Math.min(map.sourceOffsetMap.length - 1, offset));
  const sourceOffset = map.sourceOffsetMap[narrationOffset] ?? map.sourceLength;
  if (map.sectionOffsets.length) {
    const location = map.sectionOffsets.find(
      (entry) => sourceOffset >= entry.start && sourceOffset <= entry.end,
    );
    if (!location || location.sectionIndex !== state.sectionIndex) {
      marker.classList.add("hidden");
      if (location) {
        followReadingPdfPage(
          location,
          location.localStart + sourceOffset - location.start,
        );
      }
      $("#reading-underline-layer").replaceChildren();
      return;
    }
    const localCodePointOffset = location.localStart
      + Math.max(0, Math.min(location.end - location.start, sourceOffset - location.start));
    const sectionText = editorText();
    const localOffset = utf16OffsetFromCodePoints(sectionText, localCodePointOffset);
    const [sentenceStart, sentenceEnd] = sentenceBounds(sectionText, localCodePointOffset);
    updateReadingProgressUnderline(
      utf16OffsetFromCodePoints(sectionText, sentenceStart),
      utf16OffsetFromCodePoints(sectionText, sentenceEnd),
    );
    followReadingPdfPage(location, localCodePointOffset);
    updateReadingCaretPosition(marker, localOffset, sectionText);
  } else {
    const sectionText = editorText();
    const localOffset = map.plainStartOffset + utf16OffsetFromCodePoints(map.sourceText, sourceOffset);
    const [sentenceStart, sentenceEnd] = sentenceBounds(sectionText, localOffset);
    updateReadingProgressUnderline(
      utf16OffsetFromCodePoints(sectionText, sentenceStart),
      utf16OffsetFromCodePoints(sectionText, sentenceEnd),
    );
    updateReadingCaretPosition(marker, localOffset, sectionText);
  }
}

function updateReadingCaretPosition(marker, localOffset, sectionText) {
  const point = pointAtOffset(Math.min(sectionText.length, localOffset));
  const range = document.createRange();
  range.setStart(point.node, point.offset);
  range.collapse(true);
  const getCaretRect = () => {
    let bounds = range.getBoundingClientRect();
    let left = bounds.left;
    if (!bounds.height && point.node.nodeType === Node.TEXT_NODE) {
      const adjacent = document.createRange();
      if (point.offset < point.node.length) {
        adjacent.setStart(point.node, point.offset);
        adjacent.setEnd(point.node, point.offset + 1);
        bounds = adjacent.getBoundingClientRect();
        left = bounds.left;
      } else if (point.offset > 0) {
        adjacent.setStart(point.node, point.offset - 1);
        adjacent.setEnd(point.node, point.offset);
        bounds = adjacent.getBoundingClientRect();
        left = bounds.right;
      }
    }
    return { bounds, left };
  };
  const editorRect = editor.getBoundingClientRect();
  const caret = getCaretRect();
  if (!caret.bounds.height
    || caret.bounds.bottom <= editorRect.top
    || caret.bounds.top >= editorRect.bottom
    || caret.left < editorRect.left
    || caret.left > editorRect.right) {
    marker.classList.add("hidden");
    return;
  }
  marker.style.left = `${caret.left}px`;
  marker.style.top = `${caret.bounds.top}px`;
  marker.style.height = `${Math.max(14, caret.bounds.height)}px`;
  marker.classList.remove("hidden");
  state.readingCaretSection = state.sectionIndex;
}

async function togglePreview() {
  if (state.previewPreparing) {
    const requestId = ++state.previewRequestId;
    state.previewPreparing = false;
    state.previewPlaying = false;
    state.previewPaused = false;
    clearReadingCaret();
    updatePreviewButton();
    try {
      await window.pywebview.api.stop_preview();
      if (requestId === state.previewRequestId) notify("Voice preparation cancelled.");
    } catch (error) {
      notify(error.message || String(error), true);
    }
    return;
  }
  if (state.previewPlaying && !state.previewPaused) {
    try {
      await window.pywebview.api.pause_preview();
      state.previewPaused = true;
      updatePreviewButton();
    } catch (error) {
      notify(error.message || String(error), true);
    }
    return;
  }
  if (state.previewPlaying && state.previewPaused) {
    try {
      await window.pywebview.api.resume_preview();
      state.previewPaused = false;
      updatePreviewButton();
    } catch (error) {
      notify(error.message || String(error), true);
    }
    return;
  }
  const requestId = ++state.previewRequestId;
  const editorRevision = state.editorRevision;
  clearReadingCaret();
  state.previewPreparing = true;
  updatePreviewButton();
  const selection = window.getSelection();
  const readingOffset = Number.isInteger(state.capturedReadingOffset)
    ? state.capturedReadingOffset
    : selection?.rangeCount && editor.contains(selection.anchorNode)
      ? selectionOffsets().start
      : 0;
  state.capturedReadingOffset = null;
  let previewRequested = false;
  try {
    await syncCurrentSection();
    if (requestId !== state.previewRequestId) return;
    if (editorRevision !== state.editorRevision) {
      notify("The text changed while preparing narration. Press Play again to read the latest text.", true);
      return;
    }
    let text;
    let sectionOffsets = [];
    if (state.totalPages) {
      const codePointOffset = Array.from(editorText().slice(0, readingOffset)).length;
      const documentText = await window.pywebview.api.get_document_text_from_section(
        state.sectionIndex,
        codePointOffset,
      );
      text = documentText.text;
      sectionOffsets = documentText.sectionOffsets || [];
    } else {
      text = editorText().slice(readingOffset);
    }
    if (requestId !== state.previewRequestId) return;
    if (editorRevision !== state.editorRevision) {
      notify("The text changed while preparing narration. Press Play again to read the latest text.", true);
      return;
    }
    if (!text.trim()) return notify("There is no text after the cursor to read.", true);
    const settings = narrationSettings(text);
    state.readingMap = {
      sourceText: text,
      sourceLength: Array.from(text).length,
      sourceOffsetMap: settings.sourceOffsetMap,
      sectionOffsets,
      plainStartOffset: readingOffset,
    };
    const result = await window.pywebview.api.preview_audio(settings.text, settings.voice, settings.rate, settings.pitch);
    if (requestId !== state.previewRequestId) return;
    if (!result.started) throw new Error("IVONA preview could not be started.");
    previewRequested = true;
    state.previewPlaying = false;
    state.previewPreparing = true;
    state.previewPaused = false;
    updatePreviewButton();
    notify("Preparing IVONA audio.");
  } catch (error) {
    clearReadingCaret();
    if (requestId === state.previewRequestId) notify(error.message || String(error), true);
  } finally {
    if (requestId === state.previewRequestId && !previewRequested) {
      state.previewPreparing = false;
      clearReadingCaret();
      updatePreviewButton();
    }
  }
}

async function stopPreview() {
  const requestId = ++state.previewRequestId;
  state.previewPreparing = false;
  state.previewPlaying = false;
  state.previewPaused = false;
  clearReadingCaret();
  updatePreviewButton();
  try {
    await window.pywebview.api.stop_preview();
    if (requestId === state.previewRequestId) {
      notify("Reading stopped. Place the cursor and press Play to start again.");
    }
  } catch (error) {
    notify(error.message || String(error), true);
  }
}

function updateVoiceNote() {
  const note = $("#voice-note");
  const select = $("#voice-select");
  const option = select.selectedOptions[0] || select.options[0];
  if (option?.dataset.note) {
    note.textContent = option.dataset.note;
    note.classList.remove("hidden");
  } else {
    note.textContent = "";
    note.classList.add("hidden");
  }
}

function renderVoiceOptions(result) {
  const select = $("#voice-select");
  $(".voice-select").classList.remove("is-checking");
  select.replaceChildren();
  for (const voice of result.voices || []) {
    const option = document.createElement("option");
    option.value = voice.id;
    option.textContent = voice.name;
    option.disabled = !voice.available;
    option.dataset.note = voice.note || "";
    select.append(option);
  }
  if (state.preferredVoice && [...select.options].some((option) => option.value === state.preferredVoice && !option.disabled)) {
    select.value = state.preferredVoice;
  } else if (result.defaultVoice) select.value = result.defaultVoice;
  select.disabled = !(result.voices || []).some((voice) => voice.available);
  updateVoiceNote();
}

async function checkConfiguredVoice() {
  const checkId = ++state.voiceCheckId;
  const select = $("#voice-select");
  $(".voice-select").classList.add("is-checking");
  const option = document.createElement("option");
  option.textContent = "Checking SAPI…";
  option.disabled = true;
  option.dataset.note = "Starting the selected Wine instance and checking SAPI5.";
  select.replaceChildren(option);
  select.disabled = true;
  updateVoiceNote();
  $("#wine-settings-status").textContent = "Checking SAPI5 and IVONA Ricardo in the selected Wine prefix…";
  try {
    const result = await window.pywebview.api.check_voice();
    if (checkId !== state.voiceCheckId) return;
    renderVoiceOptions(result);
    if (result.winePrefix) $("#wine-prefix-input").value = result.winePrefix;
    const voice = (result.voices || []).find((item) => item.id === "ivona:ricardo");
    $("#wine-settings-status").textContent = voice?.available
      ? "IVONA Ricardo is available in this Wine instance."
      : voice?.note || result.voiceError || "IVONA Ricardo was not found in this Wine instance.";
  } catch (error) {
    if (checkId !== state.voiceCheckId) return;
    showVoiceError(error.message || String(error));
    $("#wine-settings-status").textContent = error.message || String(error);
  }
}

async function openSettings() {
  $("#settings-modal").classList.remove("hidden");
  if ($("#wine-settings-card").classList.contains("hidden")) return;
  $("#wine-settings-status").textContent = "Loading selected Wine prefix…";
  try {
    const settings = await window.pywebview.api.get_wine_settings();
    $("#wine-prefix-input").value = settings.winePrefix;
    $("#wine-settings-status").textContent = "Choose a prefix that contains the registered IVONA voice.";
  } catch (error) {
    $("#wine-settings-status").textContent = error.message || String(error);
  }
}

async function saveWinePrefix() {
  const input = $("#wine-prefix-input");
  const button = $("#save-wine-prefix");
  button.disabled = true;
  $("#wine-settings-status").textContent = "Validating Wine prefix…";
  try {
    const result = await window.pywebview.api.set_wine_prefix(input.value);
    input.value = result.winePrefix;
    $("#wine-settings-status").textContent = "Wine prefix saved. Checking IVONA Ricardo…";
    await checkConfiguredVoice();
  } catch (error) {
    $("#wine-settings-status").textContent = error.message || String(error);
    notify(error.message || String(error), true);
  } finally {
    button.disabled = false;
  }
}

async function chooseWinePrefix() {
  const button = $("#choose-wine-prefix");
  button.disabled = true;
  $("#wine-settings-status").textContent = "Choose a Wine prefix folder…";
  try {
    const result = await window.pywebview.api.select_wine_prefix();
    if (result.cancelled) {
      $("#wine-settings-status").textContent = "No Wine prefix was selected.";
      return;
    }
    $("#wine-prefix-input").value = result.winePrefix;
    await checkConfiguredVoice();
  } catch (error) {
    $("#wine-settings-status").textContent = error.message || String(error);
    notify(error.message || String(error), true);
  } finally {
    button.disabled = false;
  }
}

function showVoiceError(message) {
  const select = $("#voice-select");
  $(".voice-select").classList.remove("is-checking");
  const option = document.createElement("option");
  option.textContent = "IVONA Ricardo unavailable";
  option.disabled = true;
  option.dataset.note = message || "Could not check the IVONA voice.";
  select.replaceChildren(option);
  select.disabled = true;
  updateVoiceNote();
}

function updatePreviewButton() {
  const button = $("#play-audio");
  const stopButton = $("#stop-audio");
  button.disabled = false;
  stopButton.disabled = !(state.previewPreparing || state.previewPlaying || state.previewPaused);
  button.classList.toggle("is-playing", state.previewPlaying && !state.previewPaused);
  button.classList.toggle("is-paused", state.previewPaused);
  button.innerHTML = state.previewPreparing
    ? "<span>×</span> Cancel preparing"
    : state.previewPaused
    ? "<span>▶</span> Resume reading"
    : state.previewPlaying
      ? "<span>Ⅱ</span> Pause"
    : "<span>▶</span> Play";
  button.title = state.previewPreparing
    ? "Cancel IVONA speech synthesis"
    : state.previewPaused
    ? "Resume reading from the paused position"
    : state.previewPlaying
      ? "Pause reading"
      : "Read aloud from the editor cursor with IVONA Ricardo";
  button.setAttribute("aria-label", button.title);
}

function applyMultiCursorEdit(inputType, data) {
  const positions = [...new Set(state.cursors)].sort((a, b) => a - b);
  if (!positions.length) return false;
  const text = editorText();
  const operations = positions.map((position) => {
    if (inputType === "deleteContentBackward") return { start: Math.max(0, position - 1), end: position, insert: "" };
    if (inputType === "deleteContentForward") return { start: position, end: Math.min(text.length, position + 1), insert: "" };
    return { start: position, end: position, insert: inputType === "insertLineBreak" ? "\n" : (data || "") };
  });
  if (!operations.some((operation) => operation.start !== operation.end || operation.insert)) return true;
  recordUndo();
  for (const operation of [...operations].reverse()) replaceTextRange(operation.start, operation.end, operation.insert);
  state.cursors = operations.map((operation, index) =>
    operation.start + operation.insert.length + operations.slice(0, index).reduce((delta, prior) => delta + prior.insert.length - (prior.end - prior.start), 0),
  );
  setSelection(state.cursors.at(-1));
  state.lastValue = editorSnapshot();
  updateCursorStatus();
  updateWordCount();
  return true;
}

function moveCursors(key) {
  const text = editorText();
  state.cursors = state.cursors.map((position) => {
    if (key === "arrowleft") return Math.max(0, position - 1);
    if (key === "arrowright") return Math.min(text.length, position + 1);
    const lineStart = (position > 0 ? text.lastIndexOf("\n", position - 1) : -1) + 1;
    const foundLineEnd = text.indexOf("\n", position);
    const lineEnd = foundLineEnd < 0 ? text.length : foundLineEnd;
    if (key === "home") return lineStart;
    if (key === "end") return lineEnd;
    const column = position - lineStart;
    if (key === "arrowup") {
      if (lineStart === 0) return position;
      const previousEnd = lineStart - 1;
      const previousStart = (previousEnd > 0 ? text.lastIndexOf("\n", previousEnd - 1) : -1) + 1;
      return Math.min(previousStart + column, previousEnd);
    }
    if (lineEnd === text.length) return position;
    const nextStart = lineEnd + 1;
    const nextEndIndex = text.indexOf("\n", nextStart);
    const nextEnd = nextEndIndex < 0 ? text.length : nextEndIndex;
    return Math.min(nextStart + column, nextEnd);
  });
  state.cursors = [...new Set(state.cursors)];
  setSelection(state.cursors.at(-1));
  updateCursorStatus();
}

document.querySelectorAll(".nav-item").forEach((button) => button.addEventListener("click", () => {
  navigate(button.dataset.page);
  scheduleSessionPersist();
}));
document.querySelectorAll("[data-workspace-mode]").forEach((button) => {
  button.addEventListener("click", () => {
    setWorkspaceMode(button.dataset.workspaceMode);
    scheduleSessionPersist();
  });
});
document.querySelectorAll("[data-back]").forEach((button) => button.addEventListener("click", () => {
  navigate(button.dataset.back);
  scheduleSessionPersist();
}));
$("#open-pdf").addEventListener("click", openPdf);
$("#filters-open-pdf").addEventListener("click", openPdf);
$("#open-settings").addEventListener("click", openSettings);
$("#close-settings").addEventListener("click", () => $("#settings-modal").classList.add("hidden"));
$("#settings-modal").addEventListener("click", (event) => {
  if (event.target === $("#settings-modal")) $("#settings-modal").classList.add("hidden");
});
$("#choose-wine-prefix").addEventListener("click", chooseWinePrefix);
$("#save-wine-prefix").addEventListener("click", saveWinePrefix);
$("#wine-prefix-input").addEventListener("keydown", (event) => {
  if (event.key === "Enter") saveWinePrefix();
});
$("#check-wine-voice").addEventListener("click", checkConfiguredVoice);
$("#theme-select").addEventListener("change", async (event) => {
  const previousTheme = document.documentElement.dataset.theme || "dark";
  const selectedTheme = event.target.value;
  applyTheme(selectedTheme);
  try {
    await window.pywebview.api.set_theme(selectedTheme);
    scheduleSessionPersist();
  } catch (error) {
    applyTheme(previousTheme);
    notify(error.message || String(error), true);
  }
});
$("#apply-filters").addEventListener("click", applyFilters);
$("#save-filter-profile").addEventListener("click", saveFilterProfile);
$("#load-filter-profile").addEventListener("click", loadFilterProfile);
$("#section-previous").addEventListener("click", () => loadSection(state.sectionIndex - 1));
$("#section-next").addEventListener("click", () => loadSection(state.sectionIndex + 1));
$("#filter-current-style").addEventListener("click", toggleCurrentStyleFilter);
$("#filter-current-style").addEventListener("mouseenter", () => {
  setStylePreview(state.currentButtonStyleIds);
});
$("#filter-current-style").addEventListener("mouseleave", (event) => {
  if (!event.currentTarget.matches(":focus")) setStylePreview();
});
$("#filter-current-style").addEventListener("focus", () => {
  setStylePreview(state.currentButtonStyleIds);
});
$("#filter-current-style").addEventListener("blur", (event) => {
  if (!event.currentTarget.matches(":hover")) setStylePreview();
});
$("#style-list").addEventListener("pointerover", (event) => {
  const checkbox = event.target.closest(".style-checkbox");
  if (checkbox) setStylePreview([checkbox.value]);
});
$("#style-list").addEventListener("pointerout", (event) => {
  const checkbox = event.target.closest(".style-checkbox");
  if (checkbox && !checkbox.matches(":focus")) setStylePreview();
});
$("#style-list").addEventListener("focusin", (event) => {
  const checkbox = event.target.closest(".style-checkbox");
  if (checkbox) setStylePreview([checkbox.value]);
});
$("#style-list").addEventListener("focusout", (event) => {
  const checkbox = event.target.closest(".style-checkbox");
  if (checkbox && !checkbox.matches(":hover")) setStylePreview();
});
editor.addEventListener("pointermove", (event) => {
  const styleSpan = event.target.closest("span[data-style-id]");
  setEditorHoverStyle(styleSpan?.dataset.styleId ?? null);
});
editor.addEventListener("pointerleave", () => setEditorHoverStyle());
$("#style-list").addEventListener("change", (event) => {
  const checkbox = event.target.closest(".style-checkbox");
  if (!checkbox) return;
  if (checkbox.checked) state.selectedStyles.add(checkbox.value);
  else state.selectedStyles.delete(checkbox.value);
  updateFontStatus();
  scheduleSessionPersist();
});
$("#export-text").addEventListener("click", () => saveText("filtered-text.txt", true));
$("#export-audio").addEventListener("click", exportAudio);
$("#export-video").addEventListener("click", exportVideo);
$("#workspace-thumbnail-button").addEventListener("click", chooseVideoThumbnail);
$("#play-audio").addEventListener("click", togglePreview);
$("#stop-audio").addEventListener("click", stopPreview);
$("#play-audio").addEventListener("mousedown", () => {
  const selection = window.getSelection();
  state.capturedReadingOffset = selection?.rangeCount && editor.contains(selection.anchorNode)
    ? selectionOffsets().start
    : null;
});
$("#header-height").addEventListener("input", () => {
  renderTrimPreview();
  scheduleSessionPersist();
});
$("#footer-height").addEventListener("input", () => {
  renderTrimPreview();
  scheduleSessionPersist();
});
$("#header-height").addEventListener("change", scheduleSessionPersist);
$("#footer-height").addEventListener("change", scheduleSessionPersist);
$("#style-mode").addEventListener("change", scheduleSessionPersist);
$("#preview-page-previous").addEventListener("click", () => {
  if (state.previewPage) loadPreviewPage(state.previewPage.pageNumber - 1);
});
$("#preview-page-next").addEventListener("click", () => {
  if (state.previewPage) loadPreviewPage(state.previewPage.pageNumber + 1);
});
$("#preview-page-number").addEventListener("change", (event) => {
  const pageNumber = Number(event.target.value);
  if (!Number.isInteger(pageNumber) || pageNumber < 1 || pageNumber > state.totalPages) {
    event.target.value = state.previewPage ? String(state.previewPage.pageNumber) : "1";
    return;
  }
  loadPreviewPage(pageNumber);
});
$("#rate-slider").addEventListener("input", scheduleSessionPersist);
$("#pitch-slider").addEventListener("input", scheduleSessionPersist);
$("#voice-select").addEventListener("change", scheduleSessionPersist);
$("#continue-where-left-off").addEventListener("change", async (event) => {
  const enabled = event.target.checked;
  state.continueWhereLeftOff = enabled;
  try {
    await window.pywebview.api.set_continue_where_left_off(enabled);
    if (enabled) scheduleSessionPersist();
  } catch (error) {
    event.target.checked = !enabled;
    state.continueWhereLeftOff = !enabled;
    notify(error.message || String(error), true);
  }
});
window.addEventListener("resize", renderTrimPreview);
window.addEventListener("pagehide", () => {
  flushSessionPersist();
});
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "hidden") {
    flushSessionPersist();
  }
});
document.addEventListener("selectionchange", updateReadingCursor);
editor.addEventListener("click", updateReadingCursor);
editor.addEventListener("keyup", updateReadingCursor);
editor.addEventListener("mouseup", updateReadingCursor);
editor.addEventListener("input", updateReadingCursor);
$("#rate-slider").addEventListener("input", (event) => $("#rate-value").textContent = `${Number(event.target.value).toFixed(1)}×`);
$("#pitch-slider").addEventListener("input", (event) => $("#pitch-value").textContent = `${Number(event.target.value).toFixed(2)}×`);
$("#find-toggle").addEventListener("click", () => setFindPanel(false));
$("#replace-toggle").addEventListener("click", () => setFindPanel(true));
$("#find-close").addEventListener("click", () => {
  $("#find-panel").classList.add("hidden");
  editor.focus();
});
$("#find-next").addEventListener("click", findNext);
$("#find-previous").addEventListener("click", findPrevious);
$("#replace-one").addEventListener("click", replaceCurrent);
$("#replace-all").addEventListener("click", replaceEveryMatch);
$("#find-input").addEventListener("keydown", (event) => {
  if (event.key !== "Enter") return;
  event.preventDefault();
  if (event.shiftKey) findPrevious();
  else findNext();
});
$("#replace-input").addEventListener("keydown", (event) => {
  if (event.key !== "Enter") return;
  event.preventDefault();
  if (event.ctrlKey || event.metaKey) replaceEveryMatch();
  else if (event.shiftKey) findPrevious();
  else replaceCurrent();
});
$("#find-input").addEventListener("input", () => {
  state.findMatch = null;
  clearFindMatchHighlight();
  $("#find-status").textContent = $("#find-input").value
    ? "Press Enter to find the next match across the document."
    : "Find text across the entire document. Enter: next match · Shift+Enter: previous match · Escape: close.";
});
editor.addEventListener("scroll", renderFindMatchHighlight, { passive: true });
editor.addEventListener("input", () => {
  state.findMatch = null;
  clearFindMatchHighlight();
});
window.addEventListener("resize", renderFindMatchHighlight);
["#cut-before", "#cut-after"].forEach((selector) => {
  const button = $(selector);
  button.addEventListener("pointerdown", () => {
    updateReadingCursor();
    state.cutCursorOffset = state.cursorOffset;
  });
});
$("#cut-before").addEventListener("click", () => cutEditorAtCursor("before"));
$("#cut-after").addEventListener("click", () => cutEditorAtCursor("after"));
$("#pause-insert").addEventListener("pointerdown", () => {
  const selection = window.getSelection();
  state.pauseInsertionRange = selection?.rangeCount && editor.contains(selection.anchorNode)
    ? selectionOffsets()
    : { ...state.editorSelection };
});
$("#pause-insert").addEventListener("pointercancel", () => {
  state.pauseInsertionRange = null;
});
$("#pause-insert").addEventListener("click", async () => {
  const { start, end } = state.pauseInsertionRange || state.editorSelection;
  state.pauseInsertionRange = null;
  const marker = "[PAUSE: 1]";
  recordUndo();
  replaceTextRange(start, end, marker);
  setSelection(start + marker.length);
  state.editorSelection = { start: start + marker.length, end: start + marker.length };
  state.lastValue = editorSnapshot();
  state.editorRevision += 1;
  state.hasEdits = true;
  updateWordCount();
  updateFontStatus();
  clearTimeout(sessionPersistTimer);
  const saveOperation = pausePersistChain.then(async () => {
    const result = await persistSessionState();
    if (result?.saved === false) {
      notify("Pause inserted. Session persistence is disabled in Settings.");
    } else {
      notify("Pause inserted and saved.");
    }
  });
  pausePersistChain = saveOperation.catch((error) => {
    notify(`Pause was inserted, but could not be saved: ${error.message || String(error)}`, true);
  });
  await pausePersistChain;
});
$("#add-pronunciation").addEventListener("click", () => {
  state.pronunciations = readPronunciationsFromForm();
  state.pronunciations.push({ keyword: "", pronounce: "", activated: true, regex: false });
  renderPronunciations();
  $(".pron-keyword", $("#pronunciation-list").lastElementChild).focus();
  scheduleSessionPersist();
});
$("#pronunciation-list").addEventListener("click", (event) => {
  const button = event.target.closest(".delete-row");
  if (!button) return;
  state.pronunciations = readPronunciationsFromForm();
  state.pronunciations.splice(Number(button.closest(".pron-row").dataset.index), 1);
  renderPronunciations();
  scheduleSessionPersist();
});
$("#toggle-all").addEventListener("click", () => {
  state.pronunciations = readPronunciationsFromForm();
  const turnOn = state.pronunciations.some((item) => !item.activated);
  state.pronunciations = state.pronunciations.map((item) => ({ ...item, activated: turnOn }));
  renderPronunciations();
  scheduleSessionPersist();
});
$("#save-pronunciations").addEventListener("click", async () => {
  try {
    state.pronunciations = readPronunciationsFromForm();
    const result = await window.pywebview.api.save_pronunciations(state.pronunciations);
    if (result.cancelled) return;
    renderPronunciations();
    scheduleSessionPersist();
    notify(`Pronunciation dictionary saved to ${result.path}`);
  } catch (error) {
    notify(error.message || String(error), true);
  }
});
$("#load-pronunciations").addEventListener("click", async () => {
  try {
    const result = await window.pywebview.api.load_pronunciations();
    if (result.cancelled) return;
    state.pronunciations = result.pronunciations;
    renderPronunciations();
    scheduleSessionPersist();
    notify("Pronunciation dictionary loaded.");
  } catch (error) {
    notify(error.message || String(error), true);
  }
});
$("#pronunciation-list").addEventListener("input", () => {
  state.pronunciations = readPronunciationsFromForm();
  scheduleSessionPersist();
});
$("#pronunciation-list").addEventListener("change", () => {
  state.pronunciations = readPronunciationsFromForm();
  scheduleSessionPersist();
});
editor.addEventListener("input", () => {
  const previousContent = document.createElement("template");
  previousContent.innerHTML = state.lastValue;
  const previouslyHadText = Boolean(previousContent.content.textContent.trim());
  const becameEmpty = state.totalPages > 0 && previouslyHadText && !editorText().trim();
  remember();
  state.editorRevision += 1;
  state.hasEdits = true;
  if (state.readingMap) clearReadingCaret();
  state.cursors = [];
  updateCursorStatus();
  updateWordCount();
  updateFontStatus();
  scheduleSessionPersist();
  if (becameEmpty && !state.discardingSection) {
    void discardEmptySection();
  }
});
editor.addEventListener("blur", () => {
  state.cursors = [];
  updateCursorStatus();
  flushSessionPersist();
});
editor.addEventListener("click", (event) => {
  if (state.quickFilterSticky) {
    state.quickFilterSticky = false;
    updateFontStatus();
  }
  if (!event.altKey) {
    if (state.cursors.length) {
      state.cursors = [];
      updateCursorStatus();
    }
    return;
  }
  const { start, end } = selectionOffsets();
  if (start !== end) return;
  state.cursors.push(start);
  state.cursors = [...new Set(state.cursors)];
  updateCursorStatus();
});
editor.addEventListener("keyup", () => {
  if (!state.quickFilterSticky) return;
  state.quickFilterSticky = false;
  updateFontStatus();
});
editor.addEventListener("beforeinput", (event) => {
  if (event.inputType === "insertParagraph" || event.inputType === "insertLineBreak") {
    event.preventDefault();
    const { start, end } = selectionOffsets();
    if (state.cursors.length) applyMultiCursorEdit("insertLineBreak", "\n");
    else {
      recordUndo();
      replaceTextRange(start, end, "\n");
      state.lastValue = editorSnapshot();
      updateWordCount();
    }
    return;
  }
  if (!state.cursors.length) return;
  if (!["insertText", "insertLineBreak", "insertFromPaste", "deleteContentBackward", "deleteContentForward"].includes(event.inputType)) {
    state.cursors = [];
    updateCursorStatus();
    return;
  }
  event.preventDefault();
  const paste = event.inputType === "insertFromPaste" ? event.dataTransfer?.getData("text/plain") : null;
  applyMultiCursorEdit(event.inputType === "insertFromPaste" ? "insertText" : event.inputType, paste ?? event.data);
});
editor.addEventListener("paste", (event) => {
  event.preventDefault();
  const text = event.clipboardData.getData("text/plain");
  if (state.cursors.length) applyMultiCursorEdit("insertText", text);
  else {
    const { start, end } = selectionOffsets();
    recordUndo();
    replaceTextRange(start, end, text);
    state.lastValue = editorSnapshot();
    updateWordCount();
    updateFontStatus();
  }
});
document.addEventListener("selectionchange", () => {
  if (editor.contains(document.activeElement) || document.activeElement === editor) updateFontStatus();
});
document.addEventListener("keydown", async (event) => {
  const key = event.key.toLowerCase();
  if (document.activeElement === editor && state.cursors.length && !event.ctrlKey && !event.metaKey && ["arrowleft", "arrowright", "arrowup", "arrowdown", "home", "end"].includes(key)) {
    event.preventDefault();
    moveCursors(key);
    return;
  }
  if (!(event.ctrlKey || event.metaKey)) return;
  if (key === "a" && document.activeElement === editor) {
    state.cursors = [];
    updateCursorStatus();
  }
  if (key === "f") { event.preventDefault(); setFindPanel(false); }
  else if (key === "h") { event.preventDefault(); setFindPanel(true); }
  else if (key === "s") { event.preventDefault(); saveText(event.shiftKey ? "filtered-text-copy.txt" : "filtered-text.txt", event.shiftKey); }
  else if ((key === "z" || (key === "y" && !event.shiftKey))
    && (document.activeElement === editor
      || document.activeElement === $("#filter-current-style")
      || document.activeElement === $("#apply-filters"))) {
    event.preventDefault();
    const source = key === "z" ? state.undo : state.redo;
    const destination = key === "z" ? state.redo : state.undo;
    if (source.length) {
      const action = source.at(-1);
      if (action?.type === "filter") {
        try {
          await syncCurrentSection();
          const result = await window.pywebview.api[
            key === "z" ? "undo_filter_change" : "redo_filter_change"
          ](state.sectionIndex);
          if (!result.changed) return;
          source.pop();
          destination.push({ type: "filter" });
          restoreFilterOptions(result.filterOptions);
          state.editedSections = new Set(result.editedSections);
          showSection(result);
          state.hasEdits = state.editedSections.has(state.sectionIndex);
          updateFontStatus();
          scheduleSessionPersist();
        } catch (error) {
          notify(error.message || String(error), true);
        }
        return;
      }
      destination.push(editorSnapshot());
      editor.innerHTML = source.pop();
      state.lastValue = editorSnapshot();
      state.cursors = [];
      updateCursorStatus();
      updateWordCount();
      updateFontStatus();
    } else if (state.totalPages) {
      try {
        await syncCurrentSection();
        const result = await window.pywebview.api[key === "z" ? "undo_document_change" : "redo_document_change"]();
        if (result.changed) {
          state.editedSections = new Set(result.editedSections);
          state.sectionUndo.delete(state.sectionIndex);
          state.sectionRedo.delete(state.sectionIndex);
          state.undo = [];
          state.redo = [];
          showSection(await window.pywebview.api.get_section(state.sectionIndex));
        }
      } catch (error) {
        notify(error.message || String(error), true);
      }
    }
  }
});

window.addEventListener("pywebviewready", async () => {
  const voiceSelect = $("#voice-select");
  $(".voice-select").classList.add("is-checking");
  const checkingOption = document.createElement("option");
  checkingOption.textContent = "Checking SAPI…";
  checkingOption.disabled = true;
  checkingOption.dataset.note = "Checking SAPI5 through Wine. This may take several seconds.";
  voiceSelect.replaceChildren(checkingOption);
  voiceSelect.disabled = true;
  updateVoiceNote();

  try {
    const result = await window.pywebview.api.initialize();
    state.videoThumbnail = result.videoThumbnail || null;
    updateWorkspaceThumbnail();
    if (result.videoThumbnailError) {
      notify(`Could not load the saved video thumbnail: ${result.videoThumbnailError}`, true);
    }
    applyTheme(result.theme);
    state.continueWhereLeftOff = result.continueWhereLeftOff !== false;
    $("#continue-where-left-off").checked = state.continueWhereLeftOff;
    if (result.isLinux || /linux/i.test(navigator.userAgent)) {
      $("#wine-settings-card").classList.remove("hidden");
      $("#wine-prefix-input").value = result.winePrefix || "";
    } else {
      $("#wine-settings-card").classList.add("hidden");
    }
    $("#open-settings").classList.remove("hidden");
    state.pronunciations = result.pronunciations || [];
    renderPronunciations();
    if (result.pronunciationError) notify(`Could not read pronunciation dictionary: ${result.pronunciationError}`, true);
    if (result.resumeState) restoreSessionState(result.resumeState);
    if (result.resumeError) notify(`Could not restore the previous session: ${result.resumeError}`, true);
    voiceSelect.addEventListener("change", updateVoiceNote);
    checkConfiguredVoice();
    setInterval(async () => {
      try {
        const playback = await window.pywebview.api.is_preview_playing();
        const wasPreparing = state.previewPreparing;
        state.previewPlaying = playback.playing;
        state.previewPaused = playback.paused;
        state.previewPreparing = playback.preparing;
        if (playback.error) notify(`IVONA preview failed: ${playback.error}`, true);
        else if (wasPreparing && playback.playing) notify("IVONA Ricardo is reading from the cursor. Click Pause to pause or Resume to continue.");
        if (playback.playing || playback.paused) updateReadingCaret(playback.readingOffset);
        else if (!playback.preparing) clearReadingCaret();
        updatePreviewButton();
      } catch (error) {
        notify(error.message || String(error), true);
      }
    }, 150);
  } catch (error) {
    showVoiceError(error.message || String(error));
    notify(error.message || String(error), true);
  }
});

document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  if (!$("#find-panel").classList.contains("hidden")) {
    $("#find-panel").classList.add("hidden");
    editor.focus();
  } else {
    $("#settings-modal").classList.add("hidden");
  }
});
