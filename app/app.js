const $ = (selector, context = document) => context.querySelector(selector);
const editor = $("#editor");
const toast = $("#toast");
const state = { styles: [], pronunciations: [], undo: [], redo: [], lastValue: "", cursors: [] };
let toastTimer;

function notify(message, error = false) {
  toast.textContent = message;
  toast.style.borderColor = error ? "#a95766" : "";
  toast.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toast.classList.add("hidden"), 3600);
}

function remember(value = editor.value) {
  if (state.lastValue !== value) {
    state.undo.push(state.lastValue);
    if (state.undo.length > 100) state.undo.shift();
    state.redo = [];
    state.lastValue = value;
  }
}

function recordUndo() {
  state.undo.push(editor.value);
  if (state.undo.length > 100) state.undo.shift();
  state.redo = [];
  state.lastValue = editor.value;
}

function updateWordCount() {
  const count = editor.value.trim() ? editor.value.trim().split(/\s+/).length : 0;
  $("#word-count").textContent = `${count.toLocaleString()} ${count === 1 ? "word" : "words"}`;
}

function updateCursorStatus() {
  $("#cursor-status").textContent = state.cursors.length
    ? `${state.cursors.length} CURSOR${state.cursors.length === 1 ? "" : "S"} ACTIVE`
    : "ALT + CLICK FOR MULTI-CURSOR";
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
      <input type="checkbox" class="style-checkbox" value="${escapeHtml(style.id)}">
      <span class="font-name" title="${escapeHtml(style.font)}">${escapeHtml(style.font)}</span>
      <span class="font-size">${Number(style.size).toFixed(1)} pt</span>
      <span class="font-count">${style.count.toLocaleString()} chars</span>
    </label>`).join("");
}

function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[char]);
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
    selectedStyles: [...document.querySelectorAll(".style-checkbox:checked")].map((item) => item.value),
  };
}

async function openPdf() {
  try {
    const result = await window.pywebview.api.open_pdf();
    if (result.cancelled) return;
    state.styles = result.styles;
    editor.value = result.text;
    state.undo = [];
    state.redo = [];
    state.lastValue = editor.value;
    state.cursors = [];
    updateCursorStatus();
    $("#file-name").textContent = result.name;
    renderStyles();
    updateWordCount();
    notify(`Loaded ${result.name}`);
    navigate("editor");
  } catch (error) {
    notify(error.message || String(error), true);
  }
}

async function applyFilters() {
  try {
    const result = await window.pywebview.api.apply_filters(filterOptions());
    recordUndo();
    editor.value = result.text;
    state.lastValue = result.text;
    state.cursors = [];
    updateCursorStatus();
    updateWordCount();
    navigate("editor");
    notify("PDF filters applied.");
  } catch (error) {
    notify(error.message || String(error), true);
  }
}

function setEditorText(value, selectionStart = value.length, selectionEnd = selectionStart) {
  recordUndo();
  editor.value = value;
  state.lastValue = value;
  state.cursors = [];
  updateCursorStatus();
  editor.focus();
  editor.setSelectionRange(selectionStart, selectionEnd);
  updateWordCount();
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
    return [...editor.value.matchAll(expression)].map((match) => ({ start: match.index, end: match.index + match[0].length, text: match[0] }));
  } catch (error) {
    $("#find-status").textContent = `Invalid regular expression: ${error.message}`;
    return null;
  }
}

function findNext() {
  const matches = findMatches();
  if (matches === null) return;
  const next = matches.find((match) => match.start >= editor.selectionEnd) || matches[0];
  $("#find-status").textContent = matches.length ? `${matches.length} match${matches.length === 1 ? "" : "es"}` : "No matches";
  if (next) {
    editor.focus();
    editor.setSelectionRange(next.start, next.end);
  }
}

function replaceCurrent() {
  const matches = findMatches();
  if (matches === null) return;
  const match = matches.find((item) => item.start === editor.selectionStart && item.end === editor.selectionEnd);
  if (!match) return findNext();
  const replacement = $("#replace-input").value;
  setEditorText(editor.value.slice(0, match.start) + replacement + editor.value.slice(match.end), match.start, match.start + replacement.length);
  $("#find-status").textContent = "Replaced one match";
}

function replaceEveryMatch() {
  const matches = findMatches();
  if (matches === null) return;
  const query = $("#find-input").value;
  if (!query) return;
  try {
    const expression = $("#regex-toggle").checked ? new RegExp(query, "gm") : new RegExp(query.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "g");
    const updated = editor.value.replace(expression, $("#replace-input").value);
    const count = matches.length;
    setEditorText(updated);
    $("#find-status").textContent = `Replaced ${count} match${count === 1 ? "" : "es"}`;
  } catch (error) {
    $("#find-status").textContent = `Invalid regular expression: ${error.message}`;
  }
}

async function saveText(suggestedName = "filtered-text.txt", saveAs = false) {
  try {
    const result = await window.pywebview.api.save_text(editor.value, suggestedName, saveAs);
    if (!result.cancelled) notify(`Text saved to ${result.path}`);
  } catch (error) {
    notify(error.message || String(error), true);
  }
}

async function exportAudio() {
  const selected = $("#voice-select");
  if (!editor.value.trim()) return notify("Add or load text before exporting audio.", true);
  if (!selected.value) return notify("Select an available narrator voice.", true);
  try {
    const pronunciations = readPronunciationsFromForm();
    let text = editor.value;
    for (const item of pronunciations) {
      if (item.activated && item.keyword) text = text.split(item.keyword).join(item.pronounce);
    }
    const rate = Math.round(200 * Number($("#rate-slider").value));
    const pitch = Number($("#pitch-slider").value);
    const result = await window.pywebview.api.save_audio(text, selected.value, rate, pitch);
    if (!result.cancelled) notify(`MP3 saved to ${result.path}`);
  } catch (error) {
    notify(error.message || String(error), true);
  }
}

function applyMultiCursorEdit(inputType, data) {
  const positions = [...new Set(state.cursors)].sort((a, b) => a - b);
  if (!positions.length) return false;
  const text = editor.value;
  const operations = positions.map((position) => {
    if (inputType === "deleteContentBackward") return { start: Math.max(0, position - 1), end: position, insert: "" };
    if (inputType === "deleteContentForward") return { start: position, end: Math.min(text.length, position + 1), insert: "" };
    return { start: position, end: position, insert: inputType === "insertLineBreak" ? "\n" : (data || "") };
  });
  if (!operations.some((operation) => operation.start !== operation.end || operation.insert)) return true;
  recordUndo();
  let updated = text;
  for (const operation of [...operations].reverse()) {
    updated = updated.slice(0, operation.start) + operation.insert + updated.slice(operation.end);
  }
  const newPositions = operations.map((operation, index) =>
    operation.start + operation.insert.length + operations.slice(0, index).reduce((delta, prior) => delta + prior.insert.length - (prior.end - prior.start), 0),
  );
  editor.value = updated;
  state.lastValue = updated;
  state.cursors = newPositions;
  updateCursorStatus();
  const caret = newPositions.at(-1);
  editor.setSelectionRange(caret, caret);
  updateWordCount();
  return true;
}

document.querySelectorAll(".nav-item").forEach((button) => button.addEventListener("click", () => navigate(button.dataset.page)));
document.querySelectorAll("[data-back]").forEach((button) => button.addEventListener("click", () => navigate(button.dataset.back)));
$("#open-pdf").addEventListener("click", openPdf);
$("#filters-open-pdf").addEventListener("click", openPdf);
$("#apply-filters").addEventListener("click", applyFilters);
$("#export-text").addEventListener("click", () => saveText("filtered-text.txt", true));
$("#export-audio").addEventListener("click", exportAudio);
$("#rate-slider").addEventListener("input", (event) => $("#rate-value").textContent = `${Number(event.target.value).toFixed(1)}×`);
$("#pitch-slider").addEventListener("input", (event) => $("#pitch-value").textContent = `${Number(event.target.value).toFixed(2)}×`);
$("#find-toggle").addEventListener("click", () => setFindPanel(false));
$("#replace-toggle").addEventListener("click", () => setFindPanel(true));
$("#find-close").addEventListener("click", () => $("#find-panel").classList.add("hidden"));
$("#find-next").addEventListener("click", findNext);
$("#replace-one").addEventListener("click", replaceCurrent);
$("#replace-all").addEventListener("click", replaceEveryMatch);
$("#pause-insert").addEventListener("click", () => {
  const start = editor.selectionStart;
  const end = editor.selectionEnd;
  editor.setRangeText("[PAUSE: 1]", start, end, "end");
  editor.dispatchEvent(new Event("input", { bubbles: true }));
  editor.focus();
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
  state.pronunciations = state.pronunciations.map((item) => ({ ...item, activated: turnOn }));
  renderPronunciations();
  $("#toggle-all").textContent = turnOn ? "Disable all" : "Enable all";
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
$("#editor").addEventListener("input", () => {
  remember();
  state.cursors = [];
  updateCursorStatus();
  updateWordCount();
});
$("#editor").addEventListener("blur", () => {
  state.cursors = [];
  updateCursorStatus();
});
$("#editor").addEventListener("click", (event) => {
  if (!event.altKey || editor.selectionStart !== editor.selectionEnd) {
    if (!event.altKey && state.cursors.length) {
      state.cursors = [];
      updateCursorStatus();
    }
    return;
  }
  state.cursors.push(editor.selectionStart);
  state.cursors = [...new Set(state.cursors)];
  updateCursorStatus();
});
$("#editor").addEventListener("beforeinput", (event) => {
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
document.addEventListener("keydown", (event) => {
  const key = event.key.toLowerCase();
  if (document.activeElement === editor && state.cursors.length && !event.ctrlKey && !event.metaKey && ["arrowleft", "arrowright", "arrowup", "arrowdown", "home", "end"].includes(key)) {
    event.preventDefault();
    const text = editor.value;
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
    const caret = state.cursors.at(-1);
    editor.setSelectionRange(caret, caret);
    updateCursorStatus();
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
  else if (key === "z" || (key === "y" && !event.shiftKey)) {
    event.preventDefault();
    const source = key === "z" ? state.undo : state.redo;
    const destination = key === "z" ? state.redo : state.undo;
    if (source.length) {
      destination.push(editor.value);
      editor.value = source.pop();
      state.lastValue = editor.value;
      state.cursors = [];
      updateCursorStatus();
      updateWordCount();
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
  } catch (error) {
    notify(error.message || String(error), true);
  }
});
