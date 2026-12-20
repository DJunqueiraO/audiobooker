const $ = (selector, context = document) => context.querySelector(selector);
const editor = $("#editor");
const toast = $("#toast");
const state = {
  styles: [],
  pronunciations: [],
  undo: [],
  redo: [],
  lastValue: "",
  pdfFilteredSnapshot: null,
  selectedStyles: new Set(),
  quickStyleIds: [],
  quickFilterSticky: false,
  cursors: [],
  previewPlaying: false,
};
let toastTimer;

function notify(message, error = false) {
  toast.textContent = message;
  toast.style.borderColor = error ? "#a95766" : "";
  toast.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toast.classList.add("hidden"), 3600);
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

function renderStyledText(text, runs = []) {
  editor.replaceChildren();
  let position = 0;
  for (const run of runs) {
    const start = Math.max(position, Number(run.start));
    const end = Math.min(text.length, Number(run.end));
    if (start > position) editor.append(document.createTextNode(text.slice(position, start)));
    if (end <= start) continue;
    const span = document.createElement("span");
    span.dataset.styleId = run.id;
    span.dataset.font = run.font;
    span.dataset.size = String(run.size);
    span.dataset.bold = String(Boolean(run.bold));
    span.dataset.italic = String(Boolean(run.italic));
    span.style.fontFamily = `"${String(run.font).replace(/["\\]/g, "")}", sans-serif`;
    span.style.fontSize = `${Number(run.size)}pt`;
    if (run.bold) span.style.fontWeight = "700";
    if (run.italic) span.style.fontStyle = "italic";
    span.textContent = text.slice(start, end);
    editor.append(span);
    position = end;
  }
  if (position < text.length) editor.append(document.createTextNode(text.slice(position)));
  if (!text.length) editor.append(document.createTextNode(""));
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
  if (!selection || !selection.rangeCount || !editor.contains(selection.anchorNode)) return { start: 0, end: 0 };
  const range = selection.getRangeAt(0);
  const start = offsetAtPoint(range.startContainer, range.startOffset);
  const end = offsetAtPoint(range.endContainer, range.endOffset);
  return { start: Math.min(start, end), end: Math.max(start, end) };
}

function setSelection(start, end = start) {
  const length = editorText().length;
  const first = pointAtOffset(Math.min(length, Math.max(0, start)));
  const last = pointAtOffset(Math.min(length, Math.max(0, end)));
  const range = document.createRange();
  range.setStart(first.node, first.offset);
  range.setEnd(last.node, last.offset);
  const selection = window.getSelection();
  selection.removeAllRanges();
  selection.addRange(range);
  editor.focus();
}

function replaceTextRange(start, end, replacement) {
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

function updateStyleFilterButton(styleIds) {
  const button = $("#filter-current-style");
  const allEnabled = styleIds.length > 0 && styleIds.every((id) => state.selectedStyles.has(id));
  button.disabled = !styleIds.length || !state.styles.length;
  button.setAttribute("aria-pressed", String(allEnabled));
  button.textContent = allEnabled
    ? "Style filtered"
    : styleIds.length > 1 ? `Filter ${styleIds.length} styles` : "Filter this style";
}

function navigate(page) {
  document.querySelectorAll(".page").forEach((item) => item.classList.toggle("active", item.id === `page-${page}`));
  document.querySelectorAll(".nav-item").forEach((item) => item.classList.toggle("active", item.dataset.page === page));
  const titles = { editor: ["YOUR WORKSPACE", "Text editor"], filters: ["PDF PROCESSING", "Filters"], pronunciation: ["VOICE SETTINGS", "Pronunciation"] };
  $("#page-eyebrow").textContent = titles[page][0];
  $("#page-title").textContent = titles[page][1];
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
      <input type="text" class="pron-keyword" aria-label="Word or phrase" placeholder="Word or phrase" value="${escapeHtml(item.keyword)}">
      <input type="text" class="pron-spoken" aria-label="Spoken as" placeholder="Spoken as" value="${escapeHtml(item.pronounce)}">
      <button class="delete-row" title="Remove pronunciation" aria-label="Remove pronunciation">×</button>
    </div>`).join("");
}

function readPronunciationsFromForm() {
  return [...document.querySelectorAll(".pron-row")].map((row) => ({
    keyword: $(".pron-keyword", row).value,
    pronounce: $(".pron-spoken", row).value,
    activated: $(".pron-active", row).checked,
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

async function openPdf() {
  try {
    const result = await window.pywebview.api.open_pdf();
    if (result.cancelled) return;
    state.styles = result.styles;
    state.selectedStyles.clear();
    state.quickStyleIds = [];
    state.quickFilterSticky = false;
    $("#style-mode").value = "exclude";
    renderStyledText(result.text, result.runs);
    state.undo = [];
    state.redo = [];
    state.lastValue = editorSnapshot();
    state.pdfFilteredSnapshot = state.lastValue;
    state.cursors = [];
    updateCursorStatus();
    setSelection(0);
    $("#file-name").textContent = result.name;
    renderStyles();
    updateWordCount();
    updateFontStatus();
    notify(`Loaded ${result.name}`);
    navigate("editor");
  } catch (error) {
    notify(error.message || String(error), true);
  }
}

async function applyFilters(quickStyleIds = null) {
  if (quickStyleIds === null) {
    state.quickStyleIds = [];
    state.quickFilterSticky = false;
  }
  try {
    const result = await window.pywebview.api.apply_filters(filterOptions());
    recordUndo();
    renderStyledText(result.text, result.runs);
    state.lastValue = editorSnapshot();
    state.pdfFilteredSnapshot = state.lastValue;
    state.cursors = [];
    updateCursorStatus();
    setSelection(0);
    updateWordCount();
    updateFontStatus(quickStyleIds);
    navigate("editor");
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
  if (state.pdfFilteredSnapshot !== null && editorSnapshot() !== state.pdfFilteredSnapshot
      && !window.confirm("Applying this font filter reloads the text from the source PDF and replaces the current editor contents. Continue?")) {
    return;
  }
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
    ids.forEach((id) => enableFilter ? state.selectedStyles.delete(id) : state.selectedStyles.add(id));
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
  $("#find-panel").classList.remove("hidden");
  $("#replace-input").classList.toggle("hidden", !replace);
  $("#replace-one").classList.toggle("hidden", !replace);
  $("#replace-all").classList.toggle("hidden", !replace);
  $("#find-input").focus();
  $("#find-input").select();
}

function findMatches() {
  const query = $("#find-input").value;
  if (!query) return [];
  try {
    const expression = $("#regex-toggle").checked ? new RegExp(query, "g") : new RegExp(query.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "g");
    return [...editorText().matchAll(expression)].map((match) => ({ start: match.index, end: match.index + match[0].length, text: match[0] }));
  } catch (error) {
    $("#find-status").textContent = `Invalid regular expression: ${error.message}`;
    return null;
  }
}

function findNext() {
  const matches = findMatches();
  if (matches === null) return;
  const { end } = selectionOffsets();
  const next = matches.find((match) => match.start >= end) || matches[0];
  $("#find-status").textContent = matches.length ? `${matches.length} match${matches.length === 1 ? "" : "es"}` : "No matches";
  if (next) setSelection(next.start, next.end);
}

function replaceCurrent() {
  const matches = findMatches();
  if (matches === null) return;
  const selection = selectionOffsets();
  const match = matches.find((item) => item.start === selection.start && item.end === selection.end);
  if (!match) return findNext();
  recordUndo();
  const replacement = $("#replace-input").value;
  replaceTextRange(match.start, match.end, replacement);
  state.lastValue = editorSnapshot();
  updateWordCount();
  updateFontStatus();
  $("#find-status").textContent = "Replaced one match";
}

function replaceEveryMatch() {
  const matches = findMatches();
  if (matches === null) return;
  const query = $("#find-input").value;
  if (!query) return;
  try {
    const expression = $("#regex-toggle").checked ? new RegExp(query, "gm") : new RegExp(query.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "g");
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
    const result = await window.pywebview.api.save_text(editorText(), suggestedName, saveAs);
    if (!result.cancelled) notify(`Text saved to ${result.path}`);
  } catch (error) {
    notify(error.message || String(error), true);
  }
}

function narrationText() {
  let text = editorText();
  for (const item of readPronunciationsFromForm()) {
    if (item.activated && item.keyword) text = text.split(item.keyword).join(item.pronounce);
  }
  return text;
}

function narrationSettings() {
  const selected = $("#voice-select");
  if (!selected.value) throw new Error("Select an available narrator voice.");
  return {
    text: narrationText(),
    voice: selected.value,
    rate: Math.round(200 * Number($("#rate-slider").value)),
    pitch: Number($("#pitch-slider").value),
  };
}

async function exportAudio() {
  if (!editorText().trim()) return notify("Add or load text before exporting audio.", true);
  try {
    const settings = narrationSettings();
    const result = await window.pywebview.api.save_audio(settings.text, settings.voice, settings.rate, settings.pitch);
    if (!result.cancelled) notify(`MP3 saved to ${result.path}`);
  } catch (error) {
    notify(error.message || String(error), true);
  }
}

async function togglePreview() {
  if (state.previewPlaying) {
    try {
      await window.pywebview.api.stop_preview();
      state.previewPlaying = false;
      updatePreviewButton();
    } catch (error) {
      notify(error.message || String(error), true);
    }
    return;
  }
  if (!editorText().trim()) return notify("Add or load text before playing a preview.", true);
  try {
    const settings = narrationSettings();
    await window.pywebview.api.preview_audio(settings.text, settings.voice, settings.rate, settings.pitch);
    state.previewPlaying = true;
    updatePreviewButton();
    notify("Preview is playing. Click Stop preview to stop it.");
  } catch (error) {
    notify(error.message || String(error), true);
  }
}

function updatePreviewButton() {
  const button = $("#play-audio");
  button.innerHTML = state.previewPlaying ? "<span>■</span> Stop preview" : "<span>▶</span> Play";
  button.title = state.previewPlaying ? "Stop narration preview" : "Play narration preview";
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

document.querySelectorAll(".nav-item").forEach((button) => button.addEventListener("click", () => navigate(button.dataset.page)));
document.querySelectorAll("[data-back]").forEach((button) => button.addEventListener("click", () => navigate(button.dataset.back)));
$("#open-pdf").addEventListener("click", openPdf);
$("#filters-open-pdf").addEventListener("click", openPdf);
$("#apply-filters").addEventListener("click", applyFilters);
$("#filter-current-style").addEventListener("click", toggleCurrentStyleFilter);
$("#style-list").addEventListener("change", (event) => {
  const checkbox = event.target.closest(".style-checkbox");
  if (!checkbox) return;
  if (checkbox.checked) state.selectedStyles.add(checkbox.value);
  else state.selectedStyles.delete(checkbox.value);
  updateFontStatus();
});
$("#export-text").addEventListener("click", () => saveText("filtered-text.txt", true));
$("#export-audio").addEventListener("click", exportAudio);
$("#play-audio").addEventListener("click", togglePreview);
$("#rate-slider").addEventListener("input", (event) => $("#rate-value").textContent = `${Number(event.target.value).toFixed(1)}×`);
$("#pitch-slider").addEventListener("input", (event) => $("#pitch-value").textContent = `${Number(event.target.value).toFixed(2)}×`);
$("#find-toggle").addEventListener("click", () => setFindPanel(false));
$("#replace-toggle").addEventListener("click", () => setFindPanel(true));
$("#find-close").addEventListener("click", () => $("#find-panel").classList.add("hidden"));
$("#find-next").addEventListener("click", findNext);
$("#replace-one").addEventListener("click", replaceCurrent);
$("#replace-all").addEventListener("click", replaceEveryMatch);
$("#pause-insert").addEventListener("click", () => {
  const { start, end } = selectionOffsets();
  recordUndo();
  replaceTextRange(start, end, "[PAUSE: 1]");
  state.lastValue = editorSnapshot();
  updateWordCount();
});
$("#add-pronunciation").addEventListener("click", () => {
  state.pronunciations = readPronunciationsFromForm();
  state.pronunciations.push({ keyword: "", pronounce: "", activated: true });
  renderPronunciations();
  $(".pron-keyword", $("#pronunciation-list").lastElementChild).focus();
});
$("#pronunciation-list").addEventListener("click", (event) => {
  const button = event.target.closest(".delete-row");
  if (!button) return;
  state.pronunciations = readPronunciationsFromForm();
  state.pronunciations.splice(Number(button.closest(".pron-row").dataset.index), 1);
  renderPronunciations();
});
$("#toggle-all").addEventListener("click", () => {
  state.pronunciations = readPronunciationsFromForm();
  const turnOn = state.pronunciations.some((item) => !item.activated);
  state.pronunciations = state.pronunciations.map((item) => ({ keyword: item.keyword, pronounce: item.pronounce, activated: turnOn }));
  renderPronunciations();
});
$("#save-pronunciations").addEventListener("click", async () => {
  try {
    state.pronunciations = readPronunciationsFromForm();
    await window.pywebview.api.save_pronunciations(state.pronunciations);
    renderPronunciations();
    notify("Pronunciation dictionary saved.");
  } catch (error) {
    notify(error.message || String(error), true);
  }
});
$("#pronunciation-list").addEventListener("input", () => { state.pronunciations = readPronunciationsFromForm(); });
editor.addEventListener("input", () => {
  remember();
  state.cursors = [];
  updateCursorStatus();
  updateWordCount();
  updateFontStatus();
});
editor.addEventListener("blur", () => {
  state.cursors = [];
  updateCursorStatus();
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
document.addEventListener("keydown", (event) => {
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
  else if ((key === "z" || (key === "y" && !event.shiftKey)) && document.activeElement === editor) {
    event.preventDefault();
    const source = key === "z" ? state.undo : state.redo;
    const destination = key === "z" ? state.redo : state.undo;
    if (source.length) {
      destination.push(editorSnapshot());
      editor.innerHTML = source.pop();
      state.lastValue = editorSnapshot();
      state.cursors = [];
      updateCursorStatus();
      updateWordCount();
      updateFontStatus();
    }
  }
});

window.addEventListener("pywebviewready", async () => {
  try {
    const result = await window.pywebview.api.initialize();
    const select = $("#voice-select");
    select.innerHTML = result.voices.map((voice) =>
      `<option value="${escapeHtml(voice.id)}" ${voice.available ? "" : "disabled"}>${escapeHtml(voice.name)}${voice.available ? "" : " — not installed"}</option>`,
    ).join("");
    const firstAvailable = result.voices.find((voice) => voice.available);
    if (firstAvailable) select.value = firstAvailable.id;
    if (result.voiceError) notify(`Could not load system voices: ${result.voiceError}`, true);
    state.pronunciations = result.pronunciations || [];
    renderPronunciations();
    if (result.pronunciationError) notify(`Could not read pronunciation dictionary: ${result.pronunciationError}`, true);
    setInterval(async () => {
      try {
        state.previewPlaying = (await window.pywebview.api.is_preview_playing()).playing;
        updatePreviewButton();
      } catch (error) {
        notify(error.message || String(error), true);
      }
    }, 1000);
  } catch (error) {
    notify(error.message || String(error), true);
  }
});
