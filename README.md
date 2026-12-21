# AudioBooker

AudioBooker is a desktop PDF text editor and narration tool. It uses Python for
PDF processing and speech export, with a local HTML interface hosted in a
native webview. No Flet components or web service are used.

## Requirements

- Python 3.10 or newer
- FFmpeg available on `PATH` to export MP3 and MP4 files
- IVONA Ricardo SAPI5 voice installed and activated
- On Linux, Wine plus `winepath`, with SAPI5 and IVONA Ricardo registered in the
  same Wine prefix
- An audio player for preview: `paplay`, `pw-play`, FFplay, or `aplay` on
  Linux; Windows built-in WAV playback; or macOS `afplay`
- A desktop webview runtime. On Windows, install the WebView2 Runtime. On
  Linux, install Qt 6 libraries; on macOS, the native WebKit runtime is used.

Narration is intentionally limited to IVONA Ricardo. Windows uses the
registered SAPI5 voice; Linux launches a small Windows Script Host bridge under
Wine to synthesize WAV through SAPI5. Linux checks voice availability
asynchronously after the interface loads, so the editor remains usable while
Wine starts; failures are shown below the voice selector. The app does not
register DLLs, install SAPI, or bypass IVONA activation. During Wine-prefix
setup, matching runtime files from `voices/` are copied into the registered
IVONA installation path without overwriting existing files.
Use the gear button in the application header to enter or browse for the Wine
prefix that provides SAPI5 and IVONA, then select **Use this prefix**. The
selection is saved in
`~/.config/text-reader/settings.json` (or `$XDG_CONFIG_HOME`). This Wine
configuration is shown only on Linux. The same settings dialog lets you switch
between dark and light appearance; dark mode is the default.

On Linux, if `~/wine-balabolka` exists, it is the default IVONA prefix; otherwise
the app uses `WINEPREFIX` or its dedicated prefix when configured.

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

On Linux, to create the app's separate Wine prefix from a configured
Balabolka/IVONA prefix, run:

```shell
python main.py --setup-ivona-wine --source-wine-prefix "$HOME/wine-balabolka"
```

The optional setup copies the source prefix to
`$XDG_DATA_HOME/text-reader/wineprefix-ivona` (or
`~/.local/share/text-reader/wineprefix-ivona`), repairs links that point back to
the source prefix, and verifies IVONA through 32-bit SAPI. It never edits the
source prefix or replaces an existing app prefix. The gear menu lets you choose
any Wine prefix instead; the selected prefix is used for voice detection,
preview, and MP3 export.

## Build standalone applications

Install the runtime requirements and PyInstaller in the Python environment
used for building:

```shell
python -m pip install -r requirements.txt pyinstaller
```

Run `./build_linux.sh` on Linux to create the single-file executable
`build/AudioBooker`. Run `build_windows.sh` from Git Bash on Windows with native
Windows Python to create `build/AudioBooker.exe`; PyInstaller cannot cross-build
Windows executables from Linux. Both builds embed the web UI, application
assets, default pronunciation data, and the application icon. If a `voices/`
directory is present, its files are bundled too. The Windows executable uses
the native registered SAPI5 IVONA voice through `pyttsx3`; the Linux executable
uses the Wine SAPI5 bridge. IVONA still needs to be installed, registered, and
activated in Windows or in the configured Wine prefix respectively, and the
Windows WebView2 Runtime must be installed. Frozen builds keep user data in
the operating system's application-data directory instead of the temporary
one-file extraction directory.

## Open and filter a PDF

Choose **Open PDF** to extract text and discover the document's font families
and sizes. A progress overlay reports page extraction while a large PDF loads,
and the narrator selector shows a spinner while SAPI/IVONA availability is
being checked. In **Filters**, trim a configurable number of PDF points from the
top or bottom of every page. Select styles to remove, or switch to **Keep only
selected styles**. For large books, the editor displays up to 50 pages at a
time. Use the up/down arrows beside Find, Replace, and Pause to move between
sections. Page boundaries are marked with subtle dividers. Navigation keeps
edits in every section; filters, Find/Replace, TXT saves, and narration operate
on the full document. Applying filters keeps edited text and
deletions, applies selected font styles and trim boundaries to attributed text
in those edits, and uses the new filter settings when extracting sections that
have not been edited. An empty style selection leaves font styles unchanged,
so header/footer trimming can be applied on its own.

Use `Ctrl+F` to open Find and `Ctrl+H` to show Replace; selected editor text is
copied into the search field. Press `Enter` for the next match, `Shift+Enter`
for the previous match, and `Escape` to close the panel. Searches are
case-insensitive by default; enable **Match case** or **Regex** as needed.
Find and Replace All search the full PDF, including sections not currently visible in the
editor. Search navigation switches to the matching 50-page section and selects
the match there, scrolling the editor to keep it in view and marking it with a
subtle blue text glow. **Cut−** deletes the text before the editor cursor and
**Cut+** deletes everything after it. Press `Alt` and click in the editor to add a cursor; typing
and backspace/delete operate at each cursor. Standard selection, copy, and
paste behavior is retained.
Use **Editor**, **Split**, and **Filters** in the top bar to show either pane
alone or both side by side. The filter pane previews a PDF page with blue header
and red footer trim guides that update as the margin values change. Use the
page arrows or page-number field to inspect any page in the loaded PDF.
Use **Save filters** and **Load filters** to exchange filter settings as JSON.
The same controls on the Pronunciation page save and load pronunciation
dictionaries as JSON.

Settings remain in the existing `text-reader` configuration directory so
upgrading the app preserves prior settings and session data. The
**Continue where I left off** option is enabled by default and restores the
last PDF, edits, filter settings, voice controls, and workspace layout on the
next launch.

## Narration and exports

Choose IVONA Ricardo and adjust the speed and pitch before playing the text or
exporting audio or video. MP3 and MP4 exports read only the text currently
displayed in the EDIT area (the open section, up to 50 pages), including its
filters and saved edits; they do not include other PDF sections. Select another
section to export its text. Both formats synthesize speech in sentence-aware
chunks to support long sections while preserving pause markers. MP4 contains the
narration with a still image covering the video; choose
the image on the first export, then click the workspace thumbnail to replace it.
The selected image is remembered in application settings. Export buttons show
synthesis and encoding progress until completion. Place the
editor cursor where reading should begin, then click **Play text**. The button
changes to **Pause** during playback and **Resume** while paused; **Stop** ends
playback so you can choose another starting point.
If there is no caret or selection in the editor, playback begins at the start
of the text. A non-editable green reading caret follows the spoken position,
the current sentence is underlined in green, and the PDF preview follows the
page being read in Split and Filters views. The caret and underline freeze while
paused and disappear when playback stops. During speech generation Play offers
**Cancel preparing**. On
Linux, the app keeps one Wine/SAPI voice engine ready and synthesizes
sentence-sized chunks as they are needed. Playback starts as soon as the first
chunk is ready instead of waiting for a complete WAV, including when reading
long books. If you delete all text in the current PDF section, its pages are
discarded and the next section is loaded; the remaining page count decreases
accordingly. Generation failures are reported in the app. Play does not ask
for an export location. MP3 export requires FFmpeg. Speed is set in SAPI; pitch
is adjusted by FFmpeg.
Pause markers such as `[PAUSE: 0.1]` insert silence of the requested duration
in seconds.

When PDF text is loaded, the editor preserves extracted font family, size, and
bold/italic hints as editable rich-text runs where the local webview has a
matching font available. Selecting text or placing the caret displays the
corresponding PDF font style. Use **Filter this style** beside the font label to
toggle that style in the Filters list and apply it to the document. Use `Ctrl+Z` immediately afterward
to restore the prior filtered text and `Ctrl+Y` to reapply the filter. Pause
markers are saved with the document session and included in TXT exports.
Inserted text generally inherits the surrounding style; the PDF's embedded
font data itself is not installed or embedded.

The app and web UI use `assets/icon.svg`; Windows builds use the matching
`assets/icon.ico` for the executable and native window.

On Linux, IVONA's Windows DLLs run under Wine only when the prefix has a working
SAPI5 runtime and a registered, activated IVONA Ricardo voice. Having the DLLs
in `voices/` alone is not sufficient: they are voice-engine components, not a
standalone speech API, and require SAPI5, COM registration, and activation.
Prefix setup stages the local runtime files into Wine; it does not install SAPI,
register the voice, or bypass vendor activation. Use IVONA output subject to
the license supplied with the voice.

The pronunciation dictionary is saved as a JSON list of objects with
`keyword`, `pronounce`, `activated`, and `regex` properties. Set `regex` to
`true` to treat `keyword` as a regular expression (for example, `\n` to match
line breaks); set it to `false` for a literal phrase. Enabled replacements are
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
