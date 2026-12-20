"""Desktop PDF text reader built with Python and a native webview."""

from __future__ import annotations

import json
import copy
import os
import re
import shutil
import subprocess
import tempfile
import threading
import wave
from pathlib import Path
from typing import Any

import pdfplumber
import webview

APP_ROOT = Path(__file__).resolve().parent
WEB_ROOT = APP_ROOT / "app"
DATA_ROOT = APP_ROOT / "data"
PRONUNCIATIONS_PATH = DATA_ROOT / "pronunciations.json"
PAUSE_PATTERN = re.compile(r"\[PAUSE:\s*(\d+(?:\.\d+)?)\s*\]", re.IGNORECASE)
PAGES_PER_SECTION = 100


def _read_pronunciations() -> list[dict[str, Any]]:
    if not PRONUNCIATIONS_PATH.exists():
        return []
    with PRONUNCIATIONS_PATH.open(encoding="utf-8") as file:
        data = json.load(file)
    if not isinstance(data, list):
        raise ValueError("Pronunciation data must be a JSON list.")
    return data


def _expand_replacement(replacement: str, match: re.Match[str]) -> str:
    def expand(token: re.Match[str]) -> str:
        value = token.group(1)
        if value == "$":
            return "$"
        if value == "&":
            return match.group(0)
        if value == "`":
            return match.string[: match.start()]
        if value == "'":
            return match.string[match.end() :]
        try:
            return match.group(int(value)) or ""
        except IndexError:
            return token.group(0)

    return re.sub(r"\$(\$|&|`|'|[1-9][0-9]?)", expand, replacement)


def _registered_voices() -> list[dict[str, str]]:
    try:
        import pyttsx3

        engine = pyttsx3.init()
        voices = [
            {"id": str(voice.id), "name": str(voice.name)}
            for voice in engine.getProperty("voices")
        ]
        engine.stop()
        return voices
    except Exception as error:
        return [{"error": str(error)}]


def _bundled_voice_names() -> list[str]:
    names: set[str] = set()
    for dll in (APP_ROOT / "voices").rglob("*.dll"):
        match = re.search(r"voice[_-]([a-z]{2}(?:_[a-z]{2})?)_([a-z0-9_-]+)", dll.stem, re.I)
        if match:
            language, voice = match.groups()
            voice = re.sub(r"_(?:x86|x64)$", "", voice, flags=re.I)
            names.add(f"{voice.replace('_', ' ').title()} ({language.replace('_', '-').upper()}, bundled)")
    return sorted(names)


def _combine_voice_options() -> tuple[list[dict[str, Any]], str | None]:
    registered = _registered_voices()
    error = registered[0].get("error") if registered and "error" in registered[0] else None
    options: list[dict[str, Any]] = [
        {"id": voice["id"], "name": voice["name"], "available": True, "source": "system"}
        for voice in registered
        if "id" in voice
    ]
    for bundled_name in _bundled_voice_names():
        token = bundled_name.split(" (", 1)[0].casefold()
        installed = next(
            (voice for voice in options if token in voice["name"].casefold()),
            None,
        )
        options.append(
            {
                "id": installed["id"] if installed else f"bundled:{token}",
                "name": bundled_name,
                "available": installed is not None,
                "source": "bundled",
                "note": "" if installed else "Install/register this SAPI voice to use it.",
            }
        )
    return options, error


def extract_pdf(path: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    pages: list[dict[str, Any]] = []
    styles: dict[tuple[str, float], int] = {}
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            chars = []
            for char in page.chars:
                font = str(char.get("fontname", "Unknown"))
                size = round(float(char.get("size", 0)), 1)
                style_key = (font, size)
                styles[style_key] = styles.get(style_key, 0) + 1
                chars.append(
                    {
                        "text": char.get("text", ""),
                        "font": font,
                        "size": size,
                        "bold": bool(re.search(r"bold|black|demi|semibold", font, re.I)),
                        "italic": bool(re.search(r"italic|oblique", font, re.I)),
                        "top": float(char.get("top", 0)),
                        "bottom": float(char.get("bottom", 0)),
                        "x0": float(char.get("x0", 0)),
                    }
                )
            pages.append({"height": float(page.height), "chars": chars})
    style_list = [
        {"id": f"{font}|{size:g}", "font": font, "size": size, "count": count}
        for (font, size), count in sorted(styles.items(), key=lambda item: (-item[0][1], item[0][0]))
    ]
    return pages, style_list


def filter_pdf_document(
    pages: list[dict[str, Any]],
    styles: list[dict[str, Any]],
    options: dict[str, Any],
    start_page: int = 0,
    page_count: int | None = None,
) -> dict[str, Any]:
    selected_styles = set(options.get("selectedStyles", []))
    include_only = options.get("styleMode") == "include"
    header = max(0.0, float(options.get("headerHeight", 0) or 0))
    footer = max(0.0, float(options.get("footerHeight", 0) or 0))
    ignored_styles = {
        style["id"]
        for style in styles
        if (style["id"] in selected_styles) != include_only
    }

    page_start = max(0, min(start_page, len(pages)))
    page_stop = len(pages) if page_count is None else min(len(pages), page_start + max(0, page_count))
    extracted_pages: list[list[dict[str, Any] | None]] = []
    for page in pages[page_start:page_stop]:
        height = float(page["height"])
        visible: list[dict[str, Any]] = []
        for char in page["chars"]:
            style_id = f'{char["font"]}|{char["size"]:g}'
            if style_id in ignored_styles:
                continue
            if char["top"] < header or char["bottom"] > height - footer:
                continue
            visible.append(char)
        visible.sort(key=lambda char: (round(char["bottom"], 1), char["x0"]))

        lines: list[list[dict[str, Any]]] = []
        for char in visible:
            if not lines or abs(lines[-1][0]["bottom"] - char["bottom"]) > 3.0:
                lines.append([char])
            else:
                lines[-1].append(char)
        page_lines: list[list[dict[str, Any]]] = []
        for line in lines:
            line.sort(key=lambda char: char["x0"])
            while line and str(line[-1]["text"]).isspace():
                line.pop()
            if line:
                page_lines.append(line)
        page_output: list[dict[str, Any] | None] = []
        for line in page_lines:
            if page_output and page_output[-1] is not None and str(page_output[-1]["text"]).endswith("-"):
                page_output[-1]["text"] = str(page_output[-1]["text"])[:-1]
                if not page_output[-1]["text"]:
                    page_output.pop()
            else:
                if page_output:
                    page_output.append(None)
            page_output.extend(line)
        if page_output:
            extracted_pages.append(page_output)

    output: list[dict[str, Any] | None] = []
    page_breaks: list[int] = []
    output_offset = 0
    for page in extracted_pages:
        if output:
            output.extend([None, None])
            output_offset += 2
        output.extend(page)
        output_offset += sum(
            1 if char is None else len(str(char["text"]))
            for char in page
        )
        if page is not extracted_pages[-1]:
            page_breaks.append(output_offset)
    text_parts: list[str] = []
    runs: list[dict[str, Any]] = []
    offset = 0
    for char in output:
        if char is None:
            text_parts.append("\n")
            offset += 1
            continue
        value = str(char["text"])
        if not value:
            continue
        text_parts.append(value)
        style_id = f'{char["font"]}|{char["size"]:g}'
        style = {
            "id": style_id,
            "font": char["font"],
            "size": char["size"],
            "bold": char.get("bold", False),
            "italic": char.get("italic", False),
        }
        if runs and runs[-1]["end"] == offset and all(runs[-1][key] == style[key] for key in style):
            runs[-1]["end"] += len(value)
        else:
            runs.append({"start": offset, "end": offset + len(value), **style})
        offset += len(value)
    return {
        "text": "".join(text_parts),
        "runs": runs,
        "pageBreaks": page_breaks,
        "pageStart": page_start,
        "pageEnd": page_stop,
        "totalPages": len(pages),
        "pagesPerSection": PAGES_PER_SECTION,
    }


def filter_pdf_text(
    pages: list[dict[str, Any]],
    styles: list[dict[str, Any]],
    options: dict[str, Any],
) -> str:
    return filter_pdf_document(pages, styles, options)["text"]


def _synthesize_wav(text: str, output_path: Path, voice_id: str, rate: int) -> None:
    import pyttsx3

    engine = pyttsx3.init()
    engine.setProperty("voice", voice_id)
    engine.setProperty("rate", rate)
    engine.save_to_file(text, str(output_path))
    engine.runAndWait()
    engine.stop()
    if not output_path.exists() or output_path.stat().st_size == 0:
        raise RuntimeError("The speech engine did not create an audio file.")


def _build_audio(text: str, voice_id: str, rate: int, pitch: float, output_path: Path) -> None:
    segments = PAUSE_PATTERN.split(text)
    with tempfile.TemporaryDirectory(prefix="text-reader-") as temp_dir:
        temp = Path(temp_dir)
        wav_parts: list[Path | float] = []
        for index, value in enumerate(segments):
            if index % 2:
                duration = float(value)
                if duration:
                    wav_parts.append(duration)
            elif value.strip():
                wav_path = temp / f"speech-{index}.wav"
                _synthesize_wav(value, wav_path, voice_id, rate)
                wav_parts.append(wav_path)

        speech_paths = [part for part in wav_parts if isinstance(part, Path)]
        if not speech_paths:
            raise ValueError("There is no text to convert to speech.")

        with wave.open(str(speech_paths[0]), "rb") as first_speech:
            speech_format = first_speech.getparams()
        channels = speech_format.nchannels
        sample_width = speech_format.sampwidth
        sample_rate = speech_format.framerate
        ordered_paths: list[Path] = []
        silence_frames = b"\0" * channels * sample_width
        for index, part in enumerate(wav_parts):
            if isinstance(part, float):
                silence_path = temp / f"pause-{index}.wav"
                with wave.open(str(silence_path), "wb") as silence:
                    silence.setparams(speech_format)
                    silence.writeframes(silence_frames * int(sample_rate * part))
                ordered_paths.append(silence_path)
            else:
                ordered_paths.append(part)

        combined = temp / "combined.wav"
        with wave.open(str(combined), "wb") as output:
            output_format = None
            for part in ordered_paths:
                with wave.open(str(part), "rb") as source:
                    current_format = (
                        source.getnchannels(),
                        source.getsampwidth(),
                        source.getframerate(),
                        source.getcomptype(),
                    )
                    if output_format is None:
                        output_format = current_format
                        output.setparams(source.getparams())
                    elif current_format != output_format:
                        raise RuntimeError("The speech engine produced incompatible audio segments.")
                    output.writeframes(source.readframes(source.getnframes()))

        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            raise RuntimeError("FFmpeg is required to export MP3. Install FFmpeg and try again.")
        filters = []
        if abs(pitch - 1.0) > 0.01:
            filters.append(
                f"asetrate={sample_rate}*{pitch:.3f},aresample={sample_rate},atempo={1 / pitch:.5f}"
            )
        command = [ffmpeg, "-y", "-loglevel", "error", "-i", str(combined)]
        if filters:
            command.extend(["-af", ",".join(filters)])
        command.extend(["-codec:a", "libmp3lame", "-q:a", "3", str(output_path)])
        result = subprocess.run(command, capture_output=True, text=True, check=False)
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or "FFmpeg could not create the MP3 file.")


class DesktopApi:
    def __init__(self) -> None:
        self.window: webview.Window | None = None
        self.pages: list[dict[str, Any]] = []
        self.styles: list[dict[str, Any]] = []
        self.saved_text_path: Path | None = None
        self.preview_process: subprocess.Popen[bytes] | None = None
        self.filter_options: dict[str, Any] = {}
        self.section_edits: dict[int, dict[str, Any]] = {}
        self.document_undo: list[dict[int, dict[str, Any]]] = []
        self.document_redo: list[dict[int, dict[str, Any]]] = []

    def initialize(self) -> dict[str, Any]:
        voices, voice_error = _combine_voice_options()
        try:
            pronunciations = _read_pronunciations()
        except (OSError, json.JSONDecodeError, ValueError) as error:
            pronunciations = []
            pronunciation_error = str(error)
        else:
            pronunciation_error = None
        return {
            "voices": voices,
            "voiceError": voice_error,
            "pronunciations": pronunciations,
            "pronunciationError": pronunciation_error,
        }

    def open_pdf(self) -> dict[str, Any]:
        if not self.window:
            raise RuntimeError("The application window is not ready.")
        files = self.window.create_file_dialog(
            webview.OPEN_DIALOG,
            allow_multiple=False,
            file_types=("PDF files (*.pdf)",),
        )
        if not files:
            return {"cancelled": True}
        self.pages, self.styles = extract_pdf(str(files[0]))
        self.saved_text_path = None
        self.filter_options = {}
        self.section_edits.clear()
        self.document_undo.clear()
        self.document_redo.clear()
        document = self.get_section(0)
        return {
            "cancelled": False,
            "name": Path(files[0]).name,
            **document,
            "styles": self.styles,
        }

    def _section_bounds(self, section_index: int) -> tuple[int, int]:
        if not self.pages:
            raise ValueError("Open a PDF before loading a section.")
        if section_index < 0:
            raise ValueError("Section index cannot be negative.")
        start_page = section_index * PAGES_PER_SECTION
        if start_page >= len(self.pages):
            raise ValueError("The requested section is outside the PDF.")
        return start_page, min(PAGES_PER_SECTION, len(self.pages) - start_page)

    def get_section(self, section_index: int) -> dict[str, Any]:
        start_page, page_count = self._section_bounds(section_index)
        document = self.section_edits.get(section_index)
        if document is None:
            document = filter_pdf_document(
                self.pages,
                self.styles,
                self.filter_options,
                start_page,
                page_count,
            )
        return {
            **document,
            "sectionIndex": section_index,
            "sectionCount": (len(self.pages) + PAGES_PER_SECTION - 1) // PAGES_PER_SECTION,
        }

    def update_section(
        self,
        section_index: int,
        text: str,
        runs: list[dict[str, Any]],
        page_breaks: list[int],
    ) -> dict[str, bool]:
        start_page, page_count = self._section_bounds(section_index)
        page_end = start_page + page_count
        previous_document = self.get_section(section_index)
        if (
            previous_document["text"] != text
            or previous_document["runs"] != runs
            or previous_document["pageBreaks"] != page_breaks
        ):
            self.document_redo.clear()
        valid_runs = [
            run for run in runs
            if isinstance(run, dict)
            and 0 <= int(run.get("start", -1)) < int(run.get("end", -1)) <= len(text)
            and start_page <= int(run.get("page", start_page)) < page_end
        ]
        self.section_edits[section_index] = {
            "text": text,
            "runs": valid_runs,
            "pageBreaks": sorted(
                {int(offset) for offset in page_breaks if isinstance(offset, int) and 0 < offset < len(text)}
            ),
            "pageStart": start_page,
            "pageEnd": page_end,
            "totalPages": len(self.pages),
            "pagesPerSection": PAGES_PER_SECTION,
        }
        return {"saved": True}

    def apply_filters(self, options: dict[str, Any], section_index: int = 0) -> dict[str, Any]:
        if not self.pages:
            raise ValueError("Open a PDF before applying filters.")
        self._section_bounds(section_index)
        self.filter_options = options
        self.section_edits.clear()
        self.document_undo.clear()
        self.document_redo.clear()
        return self.get_section(section_index)

    def get_document_text(self) -> dict[str, str]:
        if not self.pages:
            raise ValueError("Open a PDF before saving or narrating a document.")
        sections = []
        section_count = (len(self.pages) + PAGES_PER_SECTION - 1) // PAGES_PER_SECTION
        for section_index in range(section_count):
            sections.append(self.get_section(section_index)["text"])
        return {"text": "\n\n".join(text for text in sections if text)}

    def find_document(self, query: str, regex: bool = False) -> dict[str, Any]:
        if not query:
            return {"matches": []}
        expression = re.compile(query if regex else re.escape(query), re.MULTILINE)
        matches = []
        section_count = (len(self.pages) + PAGES_PER_SECTION - 1) // PAGES_PER_SECTION
        if not self.pages:
            return {"matches": []}
        for section_index in range(section_count):
            text = self.get_section(section_index)["text"]
            matches.extend(
                {
                    "sectionIndex": section_index,
                    "start": match.start(),
                    "end": match.end(),
                    "text": match.group(0),
                }
                for match in expression.finditer(text)
            )
        return {"matches": matches}

    def replace_document(
        self,
        query: str,
        replacement: str,
        regex: bool = False,
        section_index: int | None = None,
        match_start: int | None = None,
    ) -> dict[str, Any]:
        if not self.pages:
            raise ValueError("Open a PDF before replacing text across the document.")
        if not query:
            return {"count": 0, "sections": [], "start": 0, "end": 0}
        expression = re.compile(query if regex else re.escape(query), re.MULTILINE)
        previous_edits = copy.deepcopy(self.section_edits)
        total_replaced = 0
        section_count = (len(self.pages) + PAGES_PER_SECTION - 1) // PAGES_PER_SECTION
        indices = [section_index] if section_index is not None else range(section_count)
        changed_sections: list[int] = []
        replaced_range: tuple[int, int] | None = None
        for current_index in indices:
            document = self.get_section(current_index)
            text = document["text"]
            matches = list(expression.finditer(text))
            if match_start is not None and current_index == section_index:
                matches = [match for match in matches if match.start() == match_start][:1]
            if not matches:
                continue
            old_runs = document["runs"]
            old_breaks = document["pageBreaks"]
            output_parts = []
            output_runs = []
            output_breaks = []
            source_position = 0
            output_position = 0

            def append_original(start: int, end: int) -> None:
                nonlocal output_position
                if end <= start:
                    return
                output_parts.append(text[start:end])
                for run in old_runs:
                    run_start = max(start, int(run["start"]))
                    run_end = min(end, int(run["end"]))
                    if run_end <= run_start:
                        continue
                    adjusted = {**run, "start": output_position + run_start - start, "end": output_position + run_end - start}
                    if output_runs and output_runs[-1]["end"] == adjusted["start"] and output_runs[-1]["id"] == adjusted["id"]:
                        output_runs[-1]["end"] = adjusted["end"]
                    else:
                        output_runs.append(adjusted)
                output_position += end - start

            for match in matches:
                append_original(source_position, match.start())
                original_breaks = [offset for offset in old_breaks if source_position <= offset <= match.start()]
                output_breaks.extend(output_position - (match.start() - offset) for offset in original_breaks)
                replacement_text = _expand_replacement(replacement, match)
                style = next(
                    (run for run in old_runs if int(run["start"]) <= match.start() < int(run["end"])),
                    None,
                )
                if replacement_text:
                    output_parts.append(replacement_text)
                    if style:
                        output_runs.append(
                            {
                                **style,
                                "start": output_position,
                                "end": output_position + len(replacement_text),
                            }
                        )
                    output_position += len(replacement_text)
                output_breaks.extend(
                    output_position
                    for offset in old_breaks
                    if match.start() < offset < match.end()
                )
                source_position = match.end()
                total_replaced += 1
            append_original(source_position, len(text))
            delta = output_position - len(text)
            output_breaks.extend(offset + delta for offset in old_breaks if offset >= source_position)
            self.section_edits[current_index] = {
                **document,
                "text": "".join(output_parts),
                "runs": output_runs,
                "pageBreaks": sorted(set(output_breaks)),
            }
            changed_sections.append(current_index)
            if current_index == section_index and matches:
                first_match = matches[0]
                replaced_range = (
                    first_match.start(),
                    first_match.start() + len(_expand_replacement(replacement, first_match)),
                )
        if total_replaced:
            self.document_undo.append(previous_edits)
            self.document_redo.clear()
        return {
            "count": total_replaced,
            "sections": changed_sections,
            "start": replaced_range[0] if replaced_range else 0,
            "end": replaced_range[1] if replaced_range else 0,
        }

    def undo_document_change(self) -> dict[str, Any]:
        if not self.document_undo:
            return {"changed": False, "editedSections": sorted(self.section_edits)}
        self.document_redo.append(copy.deepcopy(self.section_edits))
        self.section_edits = self.document_undo.pop()
        return {"changed": True, "editedSections": sorted(self.section_edits)}

    def redo_document_change(self) -> dict[str, Any]:
        if not self.document_redo:
            return {"changed": False, "editedSections": sorted(self.section_edits)}
        self.document_undo.append(copy.deepcopy(self.section_edits))
        self.section_edits = self.document_redo.pop()
        return {"changed": True, "editedSections": sorted(self.section_edits)}

    def save_text(
        self, text: str | None = None, suggested_name: str = "filtered-text.txt", save_as: bool = False
    ) -> dict[str, Any]:
        if not self.window:
            raise RuntimeError("The application window is not ready.")
        if text is None:
            text = self.get_document_text()["text"]
        path = None if save_as else self.saved_text_path
        if path is None:
            path = self.window.create_file_dialog(
                webview.SAVE_DIALOG,
                save_filename=Path(suggested_name).name,
                file_types=("Text files (*.txt)",),
            )
            if not path:
                return {"cancelled": True}
            path = Path(path).with_suffix(".txt")
        path.write_text(text, encoding="utf-8")
        self.saved_text_path = path
        return {"cancelled": False, "path": str(path)}

    def save_audio(
        self, text: str, voice_id: str, rate: int, pitch: float, suggested_name: str = "narration.mp3"
    ) -> dict[str, Any]:
        if voice_id.startswith("bundled:"):
            raise ValueError("This bundled voice is not registered with the system speech engine.")
        if not self.window:
            raise RuntimeError("The application window is not ready.")
        path = self.window.create_file_dialog(
            webview.SAVE_DIALOG,
            save_filename=Path(suggested_name).with_suffix(".mp3").name,
            file_types=("MP3 files (*.mp3)",),
        )
        if not path:
            return {"cancelled": True}
        destination = Path(path).with_suffix(".mp3")
        _build_audio(text, voice_id, int(rate), float(pitch), destination)
        return {"cancelled": False, "path": str(destination)}

    def preview_audio(self, text: str, voice_id: str, rate: int, pitch: float) -> dict[str, bool]:
        if voice_id.startswith("bundled:"):
            raise ValueError("This bundled voice is not registered with the system speech engine.")
        if not text.strip():
            raise ValueError("Add or load text before playing a preview.")
        player = shutil.which("ffplay") or shutil.which("afplay")
        if not player:
            raise RuntimeError("Audio preview requires FFplay (FFmpeg) or afplay (macOS).")
        if self.preview_process and self.preview_process.poll() is None:
            self.preview_process.terminate()

        with tempfile.NamedTemporaryFile(prefix="text-reader-preview-", suffix=".mp3", delete=False) as file:
            audio_path = Path(file.name)
        try:
            _build_audio(text, voice_id, int(rate), float(pitch), audio_path)
            if Path(player).name == "afplay":
                command = [player, str(audio_path)]
            else:
                command = [player, "-nodisp", "-autoexit", "-loglevel", "error", str(audio_path)]
            self.preview_process = subprocess.Popen(
                command,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            audio_path.unlink(missing_ok=True)
            raise

        process = self.preview_process

        def cleanup() -> None:
            process.wait()
            audio_path.unlink(missing_ok=True)

        threading.Thread(target=cleanup, daemon=True).start()
        return {"started": True}

    def is_preview_playing(self) -> dict[str, bool]:
        return {"playing": bool(self.preview_process and self.preview_process.poll() is None)}

    def stop_preview(self) -> dict[str, bool]:
        process = self.preview_process
        if process and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        return {"stopped": True}

    def save_pronunciations(self, items: list[dict[str, Any]]) -> dict[str, bool]:
        seen: set[str] = set()
        clean_items = []
        for item in items:
            keyword = str(item.get("keyword", "")).strip()
            pronounce = str(item.get("pronounce", "")).strip()
            if not keyword or not pronounce:
                raise ValueError("Each pronunciation needs both a word and a spoken form.")
            if keyword in seen:
                raise ValueError(f'The pronunciation word "{keyword}" is duplicated.')
            seen.add(keyword)
            clean_items.append(
                {"keyword": keyword, "pronounce": pronounce, "activated": bool(item.get("activated", True))}
            )
        DATA_ROOT.mkdir(parents=True, exist_ok=True)
        temporary_path = PRONUNCIATIONS_PATH.with_suffix(".tmp")
        temporary_path.write_text(json.dumps(clean_items, indent=2, ensure_ascii=False), encoding="utf-8")
        temporary_path.replace(PRONUNCIATIONS_PATH)
        return {"saved": True}


def main() -> None:
    DATA_ROOT.mkdir(parents=True, exist_ok=True)
    api = DesktopApi()
    window = webview.create_window(
        "Text Reader",
        str(WEB_ROOT / "index.html"),
        js_api=api,
        min_size=(960, 680),
        width=1280,
        height=850,
        background_color="#101114",
    )
    api.window = window
    webview.start(
        debug=os.environ.get("TEXT_READER_DEBUG") == "1",
        icon=str(APP_ROOT / "assets" / "icon.svg"),
    )


if __name__ == "__main__":
    main()
