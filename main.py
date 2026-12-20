"""Desktop PDF text reader built with Python and a native webview."""

from __future__ import annotations

import json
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


def _read_pronunciations() -> list[dict[str, Any]]:
    if not PRONUNCIATIONS_PATH.exists():
        return []
    with PRONUNCIATIONS_PATH.open(encoding="utf-8") as file:
        data = json.load(file)
    if not isinstance(data, list):
        raise ValueError("Pronunciation data must be a JSON list.")
    return data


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

    extracted_pages: list[list[dict[str, Any] | None]] = []
    for page in pages:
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
    for page in extracted_pages:
        if output:
            output.extend([None, None])
        output.extend(page)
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
    return {"text": "".join(text_parts), "runs": runs}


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
        document = filter_pdf_document(self.pages, self.styles, {})
        return {
            "cancelled": False,
            "name": Path(files[0]).name,
            **document,
            "styles": self.styles,
        }

    def apply_filters(self, options: dict[str, Any]) -> dict[str, Any]:
        if not self.pages:
            raise ValueError("Open a PDF before applying filters.")
        return filter_pdf_document(self.pages, self.styles, options)

    def save_text(
        self, text: str, suggested_name: str = "filtered-text.txt", save_as: bool = False
    ) -> dict[str, Any]:
        if not self.window:
            raise RuntimeError("The application window is not ready.")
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
