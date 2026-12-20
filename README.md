# Text Reader

Text Reader is a desktop PDF text editor and narration tool. It uses Python for
PDF processing and speech export, with a local HTML interface hosted in a
native webview. No Flet components or web service are used.

## Requirements

- Python 3.10 or newer
- FFmpeg available on `PATH` to export MP3 files
- FFplay (distributed with FFmpeg), or macOS `afplay`, for in-app audio preview
- A system speech engine and at least one installed voice
- A desktop webview runtime. On Windows, install the WebView2 Runtime. On
  Linux, install Qt 6 libraries; on macOS, the native WebKit runtime is used.

For Windows PDF narration, `pyttsx3` uses SAPI5 voices. On Linux, it normally
uses eSpeak. Available system voices are discovered from the active speech
engine.

## Install and run

From the project directory:

```shell
python -m venv .venv
```

Activate the virtual environment, then install the Python packages:

```shell
python -m pip install -r requirements.txt
python main.py
```

The application stores its pronunciation dictionary in
`data/pronunciations.json`. PDF content and exports are processed locally.

## Open and filter a PDF

Choose **Open PDF** to extract text and discover the document's font families
and sizes. In **Filters**, trim a configurable number of PDF points from the
top or bottom of every page. Select styles to remove, or switch to **Keep only
selected styles**. For large books, the editor displays up to 100 pages at a
time. Use the up/down arrows beside Find, Replace, and Pause to move between
sections. Page boundaries are marked with subtle dividers. Navigation keeps
edits in every section; filters, Find/Replace, TXT saves, and narration operate
on the full document. Applying filters reloads the full PDF and asks before
discarding edits.

Use the editor's Find and Replace controls for literal searches, or enable
**Regex** for regular-expression search. Find and Replace All search the full
PDF, including sections not currently visible in the editor. Press `Alt` and
click in the editor to add a cursor; typing and backspace/delete operate at
each cursor. Standard selection, copy, and paste behavior is retained.

## Narration and exports

Choose an installed narrator voice and adjust the speed and pitch before
playing a preview or exporting an MP3. Preview playback uses FFplay (or
`afplay` on macOS) and does not ask for an export location. MP3 export requires
FFmpeg. Voice speed is set in the speech engine; pitch is adjusted by FFmpeg.
Pause markers such as `[PAUSE: 0.1]` insert silence of the requested duration
in seconds.

When PDF text is loaded, the editor preserves extracted font family, size, and
bold/italic hints as editable rich-text runs where the local webview has a
matching font available. Selecting text or placing the caret displays the
corresponding PDF font style. Use **Filter this style** beside the font label to
toggle that style off in the source PDF text; the editor asks before reloading
the PDF if there are unsaved editor changes. Inserted text generally inherits
the surrounding style; the PDF's embedded font data itself is not installed or
embedded.

The desktop application window uses `assets/icon.svg` as its icon.

The `voices` directory is scanned for bundled SAPI voice DLL names so those
voices can be shown alongside system voices. A DLL cannot be loaded as a
portable speech engine by itself: bundled Windows voices must be installed and
registered with SAPI by their vendor before they can synthesize speech. Such
bundled entries are shown as unavailable until a matching installed voice is
found. DLLs are not registered or executed by this application.

The pronunciation dictionary is saved as a JSON list of objects with
`keyword`, `pronounce`, and `activated` properties. Enabled replacements are
applied to exported audio, leaving the editor text unchanged.

## Keyboard shortcuts

| Shortcut | Action |
| --- | --- |
| `Ctrl+F` | Find |
| `Ctrl+H` | Find and replace |
| `Ctrl+S` | Save editor text as TXT |
| `Ctrl+Shift+S` | Save editor text under another TXT name |
| `Ctrl+Z` / `Ctrl+Y` | Undo / redo |
| `Ctrl+A`, `Ctrl+C`, `Ctrl+V` | Select all, copy, paste |
