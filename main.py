"""AudioBooker desktop PDF editor and narration app built with Python and pywebview."""

from __future__ import annotations

import base64
import copy
import difflib
import json
import os
import re
import select
import signal
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import wave
import argparse
import queue
from pathlib import Path, PureWindowsPath
from typing import Any, Callable

import pdfplumber
import webview

APP_ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
WEB_ROOT = APP_ROOT / "app"
if getattr(sys, "frozen", False):
    if sys.platform == "win32":
        _USER_DATA_ROOT = Path(
            os.environ.get("LOCALAPPDATA")
            or os.environ.get("APPDATA")
            or Path.home() / "AppData" / "Local"
        )
    elif sys.platform == "darwin":
        _USER_DATA_ROOT = Path.home() / "Library" / "Application Support"
    else:
        _USER_DATA_ROOT = Path(
            os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")
        )
    DATA_ROOT = _USER_DATA_ROOT / "text-reader"
else:
    DATA_ROOT = APP_ROOT / "data"
PRONUNCIATIONS_PATH = DATA_ROOT / "pronunciations.json"
PAUSE_PATTERN = re.compile(r"\[PAUSE:\s*(\d+(?:\.\d+)?)\s*\]", re.IGNORECASE)
PAGES_PER_SECTION = 50
IVONA_VOICE_ID = "ivona:ricardo"
IVONA_BRIDGE_PATH = APP_ROOT / "app" / "ivona_sapi_bridge.vbs"
IVONA_PACKAGE_PATH = APP_ROOT / "voices" / "IVONA" / "IVONA 2 Voice"
IVONA_WINE_PREFIX = Path(
    os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")
) / "text-reader" / "wineprefix-ivona"
BALABOLKA_WINE_PREFIX = Path.home() / "wine-balabolka"
WINE_SETTINGS_PATH = Path(
    os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")
) / "text-reader" / "settings.json"
_APP_SETTINGS_LOCK = threading.RLock()


def _read_pronunciations() -> list[dict[str, Any]]:
    path = PRONUNCIATIONS_PATH
    if not path.exists():
        bundled_default = APP_ROOT / "data" / "pronunciations.json"
        if not getattr(sys, "frozen", False) or not bundled_default.is_file():
            return []
        path = bundled_default
    with path.open(encoding="utf-8") as file:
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


def _read_app_settings() -> dict[str, Any]:
    with _APP_SETTINGS_LOCK:
        if not WINE_SETTINGS_PATH.is_file():
            return {}
        settings = json.loads(WINE_SETTINGS_PATH.read_text(encoding="utf-8"))
        if not isinstance(settings, dict):
            raise ValueError("Application settings must be a JSON object.")
        return settings


def _write_app_settings(**updates: Any) -> None:
    with _APP_SETTINGS_LOCK:
        settings = _read_app_settings()
        settings.update(updates)
        _replace_app_settings(settings)


def _replace_app_settings(settings: dict[str, Any]) -> None:
    with _APP_SETTINGS_LOCK:
        _write_json_file(WINE_SETTINGS_PATH, settings)


def _video_thumbnail_data_uri(path_value: str | None) -> str | None:
    if not path_value:
        return None
    path = Path(path_value).expanduser()
    if not path.is_file():
        return None
    mime_type = {
        ".bmp": "image/bmp",
        ".jpeg": "image/jpeg",
        ".jpg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
    }.get(path.suffix.casefold())
    if not mime_type:
        raise ValueError("Choose a PNG, JPEG, WebP, or BMP thumbnail image.")
    if path.stat().st_size > 25 * 1024 * 1024:
        raise ValueError("Thumbnail images must be 25 MB or smaller.")
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime_type};base64,{encoded}"


def _write_json_file(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
        delete=False,
    ) as temporary:
        temporary_path = Path(temporary.name)
        json.dump(data, temporary, indent=2, ensure_ascii=False)
        temporary.write("\n")
    os.replace(temporary_path, path)


def _normalize_filter_options(options: dict[str, Any]) -> dict[str, Any]:
    try:
        header_height = max(0.0, float(options.get("headerHeight", 0) or 0))
        footer_height = max(0.0, float(options.get("footerHeight", 0) or 0))
    except (TypeError, ValueError) as error:
        raise ValueError("Header and footer trim values must be numbers.") from error
    style_mode = options.get("styleMode", "exclude")
    if style_mode not in {"exclude", "include"}:
        raise ValueError("Style mode must be 'exclude' or 'include'.")
    selected_styles = options.get("selectedStyles") or []
    if not isinstance(selected_styles, (list, tuple, set)) or not all(
        isinstance(style_id, str) for style_id in selected_styles
    ):
        raise ValueError("Selected font styles must be a collection of IDs.")
    return {
        "headerHeight": header_height,
        "footerHeight": footer_height,
        "styleMode": style_mode,
        "selectedStyles": list(dict.fromkeys(selected_styles)),
    }


def _dialog_path(result: Any) -> Path | None:
    if result is None:
        return None
    if isinstance(result, (str, os.PathLike)):
        return Path(result) if str(result) else None
    if isinstance(result, (tuple, list)):
        if not result:
            return None
        first = result[0]
        if isinstance(first, (tuple, list)):
            return _dialog_path(first)
        if isinstance(first, (str, os.PathLike)) and str(first):
            return Path(first)
    raise TypeError("The file dialog returned an unsupported path value.")


def _registered_voices() -> list[dict[str, Any]]:
    try:
        import pyttsx3

        engine = pyttsx3.init()
        default_id = str(engine.getProperty("voice") or "")
        voices = [
            {
                "id": str(voice.id),
                "name": str(voice.name),
                "default": str(voice.id) == default_id,
            }
            for voice in engine.getProperty("voices")
        ]
        engine.stop()
        return sorted(voices, key=lambda voice: not voice["default"])
    except Exception as error:
        return [{"error": str(error)}]


def _ivona_voice(voices: list[dict[str, Any]]) -> dict[str, Any] | None:
    return next(
        (
            voice
            for voice in voices
            if "id" in voice
            and "ivona" in voice["name"].casefold()
            and "ricardo" in voice["name"].casefold()
        ),
        None,
    )


def _wine_path(path: str | Path, direction: str) -> str:
    winepath = shutil.which("winepath")
    if not winepath:
        raise RuntimeError("winepath was not found on PATH.")
    result = subprocess.run(
        [winepath, direction, str(path)],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
        env={**os.environ, "WINEPREFIX": str(_ivona_wine_prefix())},
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "Wine could not translate a file path.")
    return result.stdout.strip()


def _configured_wine_prefix() -> Path | None:
    try:
        prefix = _read_app_settings().get("winePrefix")
        if prefix is None:
            return None
        if not isinstance(prefix, str) or not prefix.strip():
            raise ValueError("The configured Wine prefix must be a non-empty path.")
        return Path(prefix).expanduser()
    except (OSError, json.JSONDecodeError, TypeError, ValueError) as error:
        raise RuntimeError(f"Could not read Wine settings: {error}") from error


def _ivona_wine_prefix() -> Path:
    configured = _configured_wine_prefix()
    if configured is not None:
        return configured
    configured = os.environ.get("WINEPREFIX")
    if configured:
        return Path(configured).expanduser()
    if BALABOLKA_WINE_PREFIX.is_dir():
        return BALABOLKA_WINE_PREFIX
    if IVONA_WINE_PREFIX.is_dir():
        return IVONA_WINE_PREFIX
    return Path.home() / ".wine"


def _is_wine_prefix(path: Path) -> bool:
    return (
        path.is_dir()
        and (path / "drive_c").is_dir()
        and (path / "system.reg").is_file()
        and (path / "user.reg").is_file()
    )


def setup_ivona_wine_prefix(source_prefix: str | Path | None = None) -> Path:
    source = Path(source_prefix).expanduser() if source_prefix else Path.home() / "wine-balabolka"
    if not source.is_dir():
        raise FileNotFoundError(
            f"Wine source prefix was not found: {source}. Pass its path to --setup-ivona-wine."
        )
    if source.resolve() == IVONA_WINE_PREFIX.resolve():
        raise ValueError("The source and dedicated IVONA Wine prefix must be different.")
    if IVONA_WINE_PREFIX.exists():
        raise FileExistsError(
            f"The dedicated IVONA Wine prefix already exists: {IVONA_WINE_PREFIX}"
        )
    IVONA_WINE_PREFIX.parent.mkdir(parents=True, exist_ok=True)
    staging_root = Path(
        tempfile.mkdtemp(prefix=".wineprefix-ivona-", dir=IVONA_WINE_PREFIX.parent)
    )
    staged_prefix = staging_root / "prefix"
    try:
        shutil.copytree(source, staged_prefix, symlinks=True, copy_function=shutil.copy2)
        for link in staged_prefix.rglob("*"):
            if not link.is_symlink():
                continue
            try:
                relative = link.resolve(strict=False).relative_to(source.resolve())
            except ValueError:
                continue
            destination = staged_prefix / relative
            link.unlink()
            link.symlink_to(Path(os.path.relpath(destination, link.parent)))
        os.replace(staged_prefix, IVONA_WINE_PREFIX)
    finally:
        shutil.rmtree(staging_root, ignore_errors=True)
    return IVONA_WINE_PREFIX


def _stage_registered_wine_voice() -> None:
    wine = shutil.which("wine")
    if not wine or not IVONA_PACKAGE_PATH.is_dir():
        return
    environment = {**os.environ, "WINEDEBUG": "-all", "WINEPREFIX": str(_ivona_wine_prefix())}
    result = subprocess.run(
        [
            wine,
            "reg",
            "query",
            r"HKCR\Wow6432Node\CLSID\{C83287A5-30F8-3C22-A00F-6EE759FA5DF7}\InprocServer32",
            "/ve",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=15,
        env=environment,
    )
    match = re.search(r"REG_SZ\s+(.+)", result.stdout, re.IGNORECASE)
    if result.returncode or not match:
        return
    registered_engine = PureWindowsPath(match.group(1).strip())
    architecture = registered_engine.parent.name.casefold()
    if (
        registered_engine.name.casefold()
        not in {
            "ivona_sapi5_voice_v1.6.63.dll",
            "ivona_sapi5_voice_v1.6.63_x64.dll",
        }
        or architecture not in {"x86", "x64"}
        or registered_engine.parent.parent.name.casefold() != "ivona 2 voice"
        or registered_engine.parent.parent.parent.name.casefold() != "ivona"
    ):
        return

    install_root = Path(_wine_path(str(registered_engine.parent.parent), "-u"))
    copy_sources = (
        (IVONA_PACKAGE_PATH / architecture, install_root / architecture),
        (IVONA_PACKAGE_PATH / "voices", install_root / "voices"),
        (
            IVONA_PACKAGE_PATH / "Qt_4_6_3_1" / architecture,
            install_root / "Qt_4_6_3_1" / architecture,
        ),
        (IVONA_PACKAGE_PATH / "certificates", install_root / "certificates"),
    )
    for source_root, destination_root in copy_sources:
        if not source_root.is_dir():
            continue
        for source in source_root.rglob("*"):
            if source.is_symlink() or not source.is_file():
                continue
            destination = destination_root / source.relative_to(source_root)
            if destination.exists():
                continue
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)


def _wine_bridge_command(action: str, *arguments: str) -> list[str]:
    wine = shutil.which("wine")
    if not wine or not shutil.which("winepath"):
        raise RuntimeError("Wine and winepath are required to use IVONA on Linux.")
    if not IVONA_BRIDGE_PATH.is_file():
        raise RuntimeError(f"The IVONA SAPI bridge was not found: {IVONA_BRIDGE_PATH}")

    def windows_argument(argument: str) -> str:
        path = Path(argument)
        return _wine_path(path, "-w") if path.is_absolute() else argument

    return [
        wine,
        r"C:\windows\syswow64\cscript.exe",
        "//nologo",
        _wine_path(IVONA_BRIDGE_PATH, "-w"),
        action,
        *(windows_argument(argument) for argument in arguments),
    ]


def _run_wine_bridge(action: str, *arguments: str, timeout: int = 300) -> str:
    command = _wine_bridge_command(action, *arguments)
    environment = os.environ.copy()
    environment["WINEDEBUG"] = "-all"
    environment["WINEPREFIX"] = str(_ivona_wine_prefix())
    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=timeout,
        env=environment,
    )
    output = result.stdout.strip()
    if result.returncode:
        detail = next(
            (
                line.partition("=")[2]
                for line in output.splitlines()
                if line.startswith("IVONA_ERROR=")
            ),
            "",
        )
        if not detail:
            detail = output or result.stderr.strip()
        raise RuntimeError(detail or f"Wine SAPI exited with status {result.returncode}.")
    return output


def _wine_ivona_status(*, stage_voice_files: bool = False) -> tuple[bool, str]:
    if not shutil.which("wine") or not shutil.which("winepath"):
        return False, "Wine and winepath were not found on PATH."
    try:
        if stage_voice_files:
            _stage_registered_wine_voice()
        output = _run_wine_bridge("probe", timeout=45)
    except (OSError, subprocess.SubprocessError, RuntimeError) as error:
        detail = str(error)
        if "Cannot create SAPI.SpVoice" in detail:
            detail = (
                "Wine cannot load the SAPI.SpVoice runtime in this prefix. "
                "Install a compatible SAPI5 runtime, then register and activate IVONA Ricardo."
            )
        return False, detail
    if "IVONA_READY" in output.splitlines():
        return True, ""
    return False, output or "The Wine SAPI bridge did not find an installed IVONA Ricardo voice."


def _combine_voice_options() -> tuple[list[dict[str, Any]], str | None]:
    available = False
    note = ""
    if sys.platform.startswith("linux"):
        available, note = _wine_ivona_status()
        name = "IVONA Ricardo (Wine SAPI5)"
    elif sys.platform == "win32":
        registered = _registered_voices()
        voice = _ivona_voice(registered)
        available = voice is not None
        note = (
            ""
            if available
            else str(registered[0].get("error"))
            if registered and "error" in registered[0]
            else "Install and register the IVONA Ricardo SAPI5 voice."
        )
        name = "IVONA Ricardo (Windows SAPI5)"
    else:
        note = "IVONA Ricardo requires Windows SAPI5 or Wine SAPI5 on Linux."
        name = "IVONA Ricardo (unavailable on this platform)"
    return (
        [
            {
                "id": IVONA_VOICE_ID,
                "name": name,
                "available": available,
                "default": available,
                "source": "ivona",
                "note": note,
            }
        ],
        None,
    )


def extract_pdf(
    path: str,
    progress: Callable[[int, int], None] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    pages: list[dict[str, Any]] = []
    styles: dict[tuple[str, float], int] = {}
    with pdfplumber.open(path) as pdf:
        page_total = len(pdf.pages)
        if progress:
            progress(0, page_total)
        for page_number, page in enumerate(pdf.pages, start=1):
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
                        "x1": float(char.get("x1", char.get("x0", 0))),
                    }
                )
            pages.append(
                {"width": float(page.width), "height": float(page.height), "chars": chars}
            )
            if progress:
                progress(page_number, page_total)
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
    normalized_options = _normalize_filter_options(options)
    selected_styles = set(normalized_options["selectedStyles"])
    include_only = normalized_options["styleMode"] == "include"
    header = normalized_options["headerHeight"]
    footer = normalized_options["footerHeight"]
    ignored_styles = (
        {
            style["id"]
            for style in (styles or [])
            if (style["id"] in selected_styles) != include_only
        }
        if selected_styles
        else set()
    )

    page_start = max(0, min(start_page, len(pages)))
    page_stop = len(pages) if page_count is None else min(len(pages), page_start + max(0, page_count))
    extracted_pages: list[list[dict[str, Any] | None]] = []
    for page_index, page in enumerate(pages[page_start:page_stop], page_start):
        height = float(page["height"])
        visible: list[dict[str, Any]] = []
        for char in page["chars"]:
            style_id = f'{char["font"]}|{char["size"]:g}'
            if style_id in ignored_styles:
                continue
            if char["top"] < header or char["bottom"] > height - footer:
                continue
            visible.append({**char, "_page": page_index, "_page_height": height})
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
            "page": char["_page"],
            "top": float(char["top"]),
            "bottom": float(char["bottom"]),
            "pageHeight": char["_page_height"],
        }
        if (
            runs
            and runs[-1]["end"] == offset
            and all(runs[-1][key] == style[key] for key in ("id", "font", "size", "bold", "italic", "page", "pageHeight"))
            and abs(runs[-1]["top"] - style["top"]) <= 3.0
            and abs(runs[-1]["bottom"] - style["bottom"]) <= 3.0
        ):
            runs[-1]["end"] += len(value)
            runs[-1]["top"] = min(runs[-1]["top"], style["top"])
            runs[-1]["bottom"] = max(runs[-1]["bottom"], style["bottom"])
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
    if voice_id != IVONA_VOICE_ID:
        raise ValueError("This application is configured to use IVONA Ricardo only.")
    if sys.platform.startswith("linux"):
        with tempfile.TemporaryDirectory(prefix="text-reader-ivona-") as directory:
            input_path = Path(directory) / "narration.txt"
            input_path.write_text(text, encoding="utf-16")
            sapi_rate = max(-10, min(10, round((rate / 200 - 1) * 10)))
            _run_wine_bridge(
                "synthesize",
                str(input_path),
                str(output_path),
                str(sapi_rate),
            )
        if not output_path.is_file() or output_path.stat().st_size == 0:
            raise RuntimeError("Wine SAPI did not create an audio file for IVONA Ricardo.")
        return
    if sys.platform != "win32":
        raise RuntimeError("IVONA Ricardo synthesis is supported only on Windows or Linux with Wine.")

    import pyttsx3

    voice = _ivona_voice(_registered_voices())
    if not voice:
        raise RuntimeError("IVONA Ricardo is not registered with the Windows SAPI5 speech engine.")
    engine = pyttsx3.init()
    try:
        engine.setProperty("voice", voice["id"])
        engine.setProperty("rate", rate)
        engine.save_to_file(text, str(output_path))
        engine.runAndWait()
    finally:
        engine.stop()
    if not output_path.exists() or output_path.stat().st_size == 0:
        raise RuntimeError("The speech engine did not create an audio file.")


def _speech_chunks(text: str, limit: int = 420) -> list[str]:
    return [chunk for chunk, _start, _end in _speech_chunks_with_offsets(text, limit)]


def _narration_stream_items(text: str) -> list[tuple[str, str | float]]:
    return [
        (kind, value)
        for kind, value, _start, _end in _narration_stream_items_with_offsets(text)
    ]


def _narration_stream_items_with_offsets(
    text: str,
) -> list[tuple[str, str | float, int, int]]:
    items: list[tuple[str, str | float, int, int]] = []
    cursor = 0
    for marker in PAUSE_PATTERN.finditer(text):
        segment = text[cursor : marker.start()]
        segment_offset = cursor
        items.extend(
            ("speech", chunk, start + segment_offset, end + segment_offset)
            for chunk, start, end in _speech_chunks_with_offsets(segment)
        )
        duration = float(marker.group(1))
        if duration:
            items.append(("pause", duration, marker.start(), marker.start()))
        cursor = marker.end()
    items.extend(
        ("speech", chunk, start + cursor, end + cursor)
        for chunk, start, end in _speech_chunks_with_offsets(text[cursor:])
    )
    if not any(kind == "speech" for kind, _value, _start, _end in items):
        raise ValueError("There is no text to convert to speech.")
    return items


def _speech_chunks_with_offsets(text: str, limit: int = 420) -> list[tuple[str, int, int]]:
    chunks: list[tuple[str, int, int]] = []
    cursor = 0
    while len(text) - cursor > limit:
        prefix = text[cursor : cursor + limit + 1]
        sentence_ends = list(re.finditer(r"[.!?;:][\"')\]]*\s+", prefix))
        split_at = sentence_ends[-1].end() if sentence_ends else prefix.rfind(" ")
        if split_at <= 0:
            split_at = limit
        end = cursor + split_at
        chunk = text[cursor:end]
        if chunk.strip():
            chunks.append((chunk, cursor, end))
        cursor = end
    remaining = text[cursor:]
    if remaining.strip():
        chunks.append((remaining, cursor, len(text)))
    return chunks


def _speech_word_offsets(
    text: str, start_offset: int, end_offset: int, duration: float
) -> list[tuple[float, int]]:
    words = list(re.finditer(r"\S+", text))
    if not words:
        return [(0.0, start_offset), (duration, end_offset)]

    weights: list[float] = []
    for word in words:
        token = word.group()
        weight = max(1, len(token.rstrip(".,;:!?…'\"()[]{}"))) ** 0.72
        if token.endswith(("…", "...")):
            weight += 1.1
        elif token.endswith((".", "!", "?")):
            weight += 0.75
        elif token.endswith((",", ";", ":")):
            weight += 0.35
        weights.append(weight)

    total_weight = sum(weights)
    elapsed_weight = 0.0
    offsets = [(0.0, start_offset)]
    for word_index, word in enumerate(words[1:], start=1):
        elapsed_weight += weights[word_index - 1]
        offsets.append((duration * elapsed_weight / total_weight, start_offset + word.start()))
    offsets.append((duration, end_offset))
    return offsets


def _build_wav(
    text: str,
    voice_id: str,
    rate: int,
    output_path: Path,
    pitch: float = 1.0,
    progress: Callable[[float, str], None] | None = None,
) -> None:
    segments = _narration_stream_items_with_offsets(text)
    total_speech_chars = sum(
        len(str(value)) for kind, value, _start, _end in segments if kind == "speech"
    )
    completed_speech_chars = 0
    if progress:
        progress(0, "Synthesizing speech")
    with tempfile.TemporaryDirectory(prefix="text-reader-") as temp_dir:
        temp = Path(temp_dir)
        wav_parts: list[Path | float] = []
        for index, (kind, value, _start, _end) in enumerate(segments):
            if kind == "pause":
                duration = float(value)
                if duration:
                    wav_parts.append(duration)
                continue
            wav_path = temp / f"speech-{index}.wav"
            _synthesize_wav(str(value), wav_path, voice_id, rate)
            wav_parts.append(wav_path)
            completed_speech_chars += len(str(value))
            if progress:
                progress(
                    88 * completed_speech_chars / total_speech_chars,
                    "Synthesizing speech",
                )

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

        with wave.open(str(output_path), "wb") as output:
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

    if progress:
        progress(90, "Encoding MP3")
    if abs(pitch - 1.0) > 0.01:
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            raise RuntimeError("FFmpeg is required to adjust pitch during preview.")
        adjusted = output_path.with_name(f"{output_path.stem}-pitched.wav")
        command = [
            ffmpeg,
            "-y",
            "-loglevel",
            "error",
            "-i",
            str(output_path),
            "-af",
            f"asetrate={sample_rate}*{pitch:.3f},aresample={sample_rate},atempo={1 / pitch:.5f}",
            "-c:a",
            "pcm_s16le",
            str(adjusted),
        ]
        result = subprocess.run(command, capture_output=True, text=True, check=False)
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or "FFmpeg could not adjust preview pitch.")
        adjusted.replace(output_path)


def _build_audio(
    text: str,
    voice_id: str,
    rate: int,
    pitch: float,
    output_path: Path,
    progress: Callable[[float, str], None] | None = None,
) -> None:
    with tempfile.TemporaryDirectory(prefix="text-reader-") as temp_dir:
        combined = Path(temp_dir) / "combined.wav"
        _build_wav(text, voice_id, rate, combined, progress=progress)
        with wave.open(str(combined), "rb") as source:
            sample_rate = source.getframerate()
            duration = source.getnframes() / sample_rate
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
        output_path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{output_path.stem}-",
            suffix=".mp3",
            dir=output_path.parent,
        )
        os.close(descriptor)
        temporary_output = Path(temporary_name)
        try:
            command.extend([
                "-codec:a", "libmp3lame", "-q:a", "3",
                "-progress", "pipe:1", "-nostats", str(temporary_output),
            ])
            process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            if not process.stdout:
                process.kill()
                process.wait()
                raise RuntimeError("Could not read MP3 encoder progress.")
            last_progress = 90.0
            for line in process.stdout:
                key, separator, value = line.strip().partition("=")
                if not separator or key not in {"out_time_us", "out_time_ms"}:
                    continue
                try:
                    elapsed = int(value) / 1_000_000
                except ValueError:
                    continue
                current_progress = min(99.5, 90 + 9.5 * elapsed / max(duration, 0.001))
                if current_progress > last_progress:
                    last_progress = current_progress
                    if progress:
                        progress(current_progress, "Encoding MP3")
            error_output = process.stderr.read() if process.stderr else ""
            return_code = process.wait()
            if return_code:
                raise RuntimeError(error_output.strip() or "FFmpeg could not create the MP3 file.")
            if not temporary_output.is_file() or temporary_output.stat().st_size == 0:
                raise RuntimeError("FFmpeg completed without creating a valid MP3 file.")
            os.replace(temporary_output, output_path)
            if progress:
                progress(100, "Export complete")
        finally:
            temporary_output.unlink(missing_ok=True)


def _build_video(
    text: str,
    voice_id: str,
    rate: int,
    pitch: float,
    thumbnail_path: Path,
    output_path: Path,
    progress: Callable[[float, str], None] | None = None,
) -> None:
    if not thumbnail_path.is_file():
        raise FileNotFoundError(f"The selected video thumbnail was not found: {thumbnail_path}")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("FFmpeg is required to export MP4 video. Install FFmpeg and try again.")

    with tempfile.TemporaryDirectory(prefix="text-reader-video-") as temp_dir:
        audio_path = Path(temp_dir) / "narration.wav"
        _build_wav(text, voice_id, rate, audio_path, pitch, progress)
        with wave.open(str(audio_path), "rb") as audio:
            duration = audio.getnframes() / audio.getframerate()

        output_path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{output_path.stem}-",
            suffix=".mp4",
            dir=output_path.parent,
        )
        os.close(descriptor)
        temporary_output = Path(temporary_name)
        try:
            process = subprocess.Popen(
                [
                    ffmpeg,
                    "-y",
                    "-loglevel", "error",
                    "-loop", "1",
                    "-framerate", "30",
                    "-i", str(thumbnail_path),
                    "-i", str(audio_path),
                    "-map", "0:v:0",
                    "-map", "1:a:0",
                    "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
                    "-c:v", "libx264",
                    "-tune", "stillimage",
                    "-pix_fmt", "yuv420p",
                    "-c:a", "aac",
                    "-b:a", "192k",
                    "-shortest",
                    "-movflags", "+faststart",
                    "-progress", "pipe:1",
                    "-nostats",
                    str(temporary_output),
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            if not process.stdout:
                process.kill()
                process.wait()
                raise RuntimeError("Could not read MP4 encoder progress.")
            last_progress = 90.0
            for line in process.stdout:
                key, separator, value = line.strip().partition("=")
                if not separator or key not in {"out_time_us", "out_time_ms"}:
                    continue
                try:
                    elapsed = int(value) / 1_000_000
                except ValueError:
                    continue
                current_progress = min(99.5, 90 + 9.5 * elapsed / max(duration, 0.001))
                if current_progress > last_progress:
                    last_progress = current_progress
                    if progress:
                        progress(current_progress, "Encoding MP4 video")
            error_output = process.stderr.read() if process.stderr else ""
            return_code = process.wait()
            if return_code:
                raise RuntimeError(error_output.strip() or "FFmpeg could not create the MP4 file.")
            if not temporary_output.is_file() or temporary_output.stat().st_size == 0:
                raise RuntimeError("FFmpeg completed without creating a valid MP4 file.")
            os.replace(temporary_output, output_path)
            if progress:
                progress(100, "Export complete")
        finally:
            temporary_output.unlink(missing_ok=True)


class DesktopApi:
    def __init__(self) -> None:
        self.window: webview.Window | None = None
        self.pages: list[dict[str, Any]] = []
        self.styles: list[dict[str, Any]] = []
        self.saved_text_path: Path | None = None
        self.preview_process: subprocess.Popen[bytes] | None = None
        self.preview_audio_path: Path | None = None
        self.preview_native = False
        self.preview_deadline = 0.0
        self.preview_paused = False
        self.preview_preparing = False
        self.preview_error: str | None = None
        self.preview_request_id = 0
        self.preview_reading_start = 0
        self.preview_reading_end = 0
        self.preview_reading_started_at = 0.0
        self.preview_reading_duration = 0.0
        self.preview_reading_paused_offset = 0
        self.preview_reading_word_offsets: list[tuple[float, int]] = []
        self.preview_reading_elapsed_before_pause = 0.0
        self.audio_export_lock = threading.RLock()
        self.audio_export_token: str | None = None
        self.audio_export_status: dict[str, dict[str, Any]] = {}
        self.pdf_open_lock = threading.RLock()
        self.pdf_open_token: str | None = None
        self.pdf_open_status: dict[str, dict[str, Any]] = {}
        self.wine_voice_bridge: subprocess.Popen[str] | None = None
        self.wine_voice_root: Path | None = None
        self.wine_voice_lock = threading.Lock()
        self.wine_voice_start_lock = threading.Lock()
        self.wine_voice_request_id = 0
        self.filter_options: dict[str, Any] = {}
        self.filter_undo: list[dict[str, Any]] = []
        self.filter_redo: list[dict[str, Any]] = []
        self.pdf_path: Path | None = None
        self.section_edits: dict[int, dict[str, Any]] = {}
        self.document_undo: list[dict[int, dict[str, Any]]] = []
        self.document_redo: list[dict[int, dict[str, Any]]] = []

    def initialize(self) -> dict[str, Any]:
        settings = _read_app_settings()
        try:
            video_thumbnail = _video_thumbnail_data_uri(
                settings.get("videoThumbnailPath")
            )
        except (OSError, TypeError, ValueError) as error:
            video_thumbnail = None
            video_thumbnail_error = str(error)
        else:
            video_thumbnail_error = None
        try:
            pronunciations = _read_pronunciations()
        except (OSError, json.JSONDecodeError, ValueError) as error:
            pronunciations = []
            pronunciation_error = str(error)
        else:
            pronunciation_error = None
        continue_where_left_off = settings.get("continueWhereLeftOff", True) is not False
        resume_state = None
        resume_error = None
        if continue_where_left_off and isinstance(settings.get("sessionState"), dict):
            try:
                resume_state = self._restore_session_state(settings["sessionState"])
            except (OSError, ValueError, KeyError, TypeError) as error:
                resume_error = str(error)
        return {
            "pronunciations": pronunciations,
            "pronunciationError": pronunciation_error,
            "videoThumbnail": video_thumbnail,
            "videoThumbnailError": video_thumbnail_error,
            "isLinux": sys.platform.startswith("linux"),
            "theme": settings.get("theme", "dark"),
            "winePrefix": str(_ivona_wine_prefix()) if sys.platform.startswith("linux") else "",
            "continueWhereLeftOff": continue_where_left_off,
            "resumeState": resume_state,
            "resumeError": resume_error,
        }

    def set_theme(self, theme: str) -> dict[str, str]:
        if theme not in {"dark", "light"}:
            raise ValueError("Theme must be either 'dark' or 'light'.")
        _write_app_settings(theme=theme)
        return {"theme": theme}

    def set_continue_where_left_off(self, enabled: bool) -> dict[str, bool]:
        if not isinstance(enabled, bool):
            raise ValueError("Continue where I left off must be enabled or disabled.")
        _write_app_settings(continueWhereLeftOff=enabled)
        if not enabled:
            with _APP_SETTINGS_LOCK:
                settings = _read_app_settings()
                settings.pop("sessionState", None)
                _replace_app_settings(settings)
        return {"enabled": enabled}

    def check_voice(self) -> dict[str, Any]:
        if sys.platform.startswith("linux"):
            try:
                self._ensure_wine_voice_bridge()
            except (OSError, RuntimeError, subprocess.SubprocessError) as error:
                voices = [
                    {
                        "id": IVONA_VOICE_ID,
                        "name": "IVONA Ricardo (Wine SAPI5)",
                        "available": False,
                        "default": False,
                        "source": "ivona",
                        "note": str(error),
                    }
                ]
                voice_error = None
            else:
                voices = [
                    {
                        "id": IVONA_VOICE_ID,
                        "name": "IVONA Ricardo (Wine SAPI5)",
                        "available": True,
                        "default": True,
                        "source": "ivona",
                        "note": "",
                    }
                ]
                voice_error = None
        else:
            voices, voice_error = _combine_voice_options()
        return {
            "voices": voices,
            "defaultVoice": next(
                (voice["id"] for voice in voices if voice.get("default") and voice["available"]),
                next((voice["id"] for voice in voices if voice["available"]), ""),
            ),
            "voiceError": voice_error,
            "winePrefix": str(_ivona_wine_prefix()) if sys.platform.startswith("linux") else "",
        }

    def _ensure_wine_voice_bridge(self) -> subprocess.Popen[str]:
        process = self.wine_voice_bridge
        if process and process.poll() is None:
            return process
        with self.wine_voice_start_lock:
            process = self.wine_voice_bridge
            if process and process.poll() is None:
                return process
            self.wine_voice_bridge = None
            if self.wine_voice_root:
                shutil.rmtree(self.wine_voice_root, ignore_errors=True)
            root = Path(tempfile.mkdtemp(prefix="text-reader-ivona-engine-"))
            input_directory = root / "input"
            output_directory = root / "output"
            input_directory.mkdir()
            output_directory.mkdir()
            request_path = root / "request"
            stop_path = root / "stop"
            environment = os.environ.copy()
            environment["WINEDEBUG"] = "-all"
            environment["WINEPREFIX"] = str(_ivona_wine_prefix())
            command = _wine_bridge_command(
                "serve",
                str(input_directory),
                str(output_directory),
                str(request_path),
                str(stop_path),
            )
            process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                env=environment,
            )
            if not process.stdout:
                process.terminate()
                raise RuntimeError("Could not read the IVONA Wine bridge status.")
            readable, _, _ = select.select([process.stdout], [], [], 45)
            response = process.stdout.readline().strip() if readable else ""
            if response != "IVONA_SERVER_READY":
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
                shutil.rmtree(root, ignore_errors=True)
                raise RuntimeError(
                    response.partition("=")[2]
                    if response.startswith("IVONA_ERROR=")
                    else response or "Wine SAPI did not start the persistent IVONA engine."
                )
            self.wine_voice_root = root
            self.wine_voice_bridge = process
            return process

    def _synthesize_warm_voice_chunk(
        self,
        text: str,
        rate: int,
        request_id: int,
        cancelled: threading.Event | None = None,
    ) -> Path:
        with self.wine_voice_lock:
            process = self._ensure_wine_voice_bridge()
            if not process.stdout or not self.wine_voice_root:
                raise RuntimeError("The persistent IVONA engine is not available.")
            self.wine_voice_request_id += 1
            engine_request = str(self.wine_voice_request_id)
            input_path = self.wine_voice_root / "input" / f"{engine_request}.txt"
            output_path = self.wine_voice_root / "output" / f"{engine_request}.wav"
            done_path = output_path.with_suffix(".wav.done")
            input_path.write_text(text, encoding="utf-16")
            request_path = self.wine_voice_root / "request"
            temporary_request = self.wine_voice_root / "request.tmp"
            temporary_request.write_text(
                f"{engine_request}|{max(-10, min(10, round((rate / 200 - 1) * 10)))}",
                encoding="ascii",
            )
            os.replace(temporary_request, request_path)
            while True:
                if request_id != self.preview_request_id or (
                    cancelled and cancelled.is_set()
                ):
                    raise RuntimeError("Narration was cancelled.")
                if process.poll() is not None:
                    response = ""
                    if select.select([process.stdout], [], [], 0)[0]:
                        response = process.stdout.readline().strip()
                    detail = (
                        response.partition("=")[2]
                        if response.startswith("IVONA_ERROR=")
                        else response
                    )
                    raise RuntimeError(
                        detail or "The persistent IVONA Wine engine stopped unexpectedly."
                    )
                if done_path.is_file():
                    if not output_path.is_file():
                        raise RuntimeError("IVONA reported success without creating its WAV chunk.")
                    done_path.unlink()
                    input_path.unlink(missing_ok=True)
                    return output_path
                time.sleep(0.05)

    def close(self) -> None:
        self.stop_preview()
        self._stop_wine_voice_bridge()

    def _stop_wine_voice_bridge(self) -> None:
        process = self.wine_voice_bridge
        self.wine_voice_bridge = None
        if process and process.poll() is None:
            if self.wine_voice_root:
                (self.wine_voice_root / "stop").touch()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
        if self.wine_voice_root:
            shutil.rmtree(self.wine_voice_root, ignore_errors=True)
            self.wine_voice_root = None

    def get_wine_settings(self) -> dict[str, str]:
        if not sys.platform.startswith("linux"):
            raise RuntimeError("Wine prefix settings are available only on Linux.")
        return {"winePrefix": str(_ivona_wine_prefix())}

    def set_wine_prefix(self, prefix_path: str) -> dict[str, str]:
        if not sys.platform.startswith("linux"):
            raise RuntimeError("Wine prefix settings are available only on Linux.")
        prefix = Path(prefix_path).expanduser().resolve()
        if not _is_wine_prefix(prefix):
            raise ValueError(
                "The selected folder is not a Wine prefix. It must contain "
                "system.reg, user.reg, and drive_c."
            )
        current_prefix = _ivona_wine_prefix().resolve()
        _write_app_settings(winePrefix=str(prefix))
        if prefix != current_prefix:
            self.stop_preview()
            self._stop_wine_voice_bridge()
        return {"winePrefix": str(prefix)}

    def select_wine_prefix(self) -> dict[str, Any]:
        if not sys.platform.startswith("linux"):
            raise RuntimeError("Wine prefix settings are available only on Linux.")
        if not self.window:
            raise RuntimeError("The application window is not ready.")
        try:
            current = _ivona_wine_prefix()
        except RuntimeError:
            current = Path.home()
        selected = self.window.create_file_dialog(
            webview.FileDialog.FOLDER,
            directory=str(current) if current.is_dir() else str(Path.home()),
        )
        if not selected:
            return {"cancelled": True}
        return {
            "cancelled": False,
            **self.set_wine_prefix(selected[0]),
        }

    def open_pdf(self) -> dict[str, Any]:
        if not self.window:
            raise RuntimeError("The application window is not ready.")
        path = _dialog_path(self.window.create_file_dialog(
            webview.FileDialog.OPEN,
            allow_multiple=False,
            file_types=("PDF files (*.pdf)",),
        ))
        if not path:
            return {"cancelled": True}
        return self._load_pdf(path)

    def start_open_pdf(self) -> dict[str, Any]:
        if not self.window:
            raise RuntimeError("The application window is not ready.")
        with self.pdf_open_lock:
            if self.pdf_open_token:
                status = self.pdf_open_status.get(self.pdf_open_token, {})
                if not status.get("done"):
                    raise RuntimeError("A PDF is already being opened.")
            self.pdf_open_status = {
                key: value
                for key, value in self.pdf_open_status.items()
                if not value.get("done")
            }
            token = uuid.uuid4().hex
            self.pdf_open_token = token
            self.pdf_open_status[token] = {
                "progress": 0.0,
                "stage": "Choose a PDF",
                "done": False,
                "cancelled": False,
                "error": None,
                "result": None,
            }

        try:
            path = _dialog_path(self.window.create_file_dialog(
                webview.FileDialog.OPEN,
                allow_multiple=False,
                file_types=("PDF files (*.pdf)",),
            ))
        except Exception:
            with self.pdf_open_lock:
                self.pdf_open_status.pop(token, None)
                if self.pdf_open_token == token:
                    self.pdf_open_token = None
            raise
        if not path:
            with self.pdf_open_lock:
                self.pdf_open_status[token].update(done=True, cancelled=True)
                if self.pdf_open_token == token:
                    self.pdf_open_token = None
            return {"cancelled": True}

        with self.pdf_open_lock:
            self.pdf_open_status[token].update(
                stage="Reading PDF pages",
                name=path.name,
            )
        worker = threading.Thread(
            target=self._run_pdf_open,
            args=(token, path),
            daemon=True,
        )
        try:
            worker.start()
        except RuntimeError as error:
            with self.pdf_open_lock:
                self.pdf_open_status[token].update(done=True, error=str(error))
                if self.pdf_open_token == token:
                    self.pdf_open_token = None
            raise
        return {"cancelled": False, "token": token}

    def _run_pdf_open(self, token: str, path: Path) -> None:
        def update_progress(completed_pages: int, total_pages: int) -> None:
            progress = (
                95.0 if total_pages == 0
                else 95.0 * completed_pages / total_pages
            )
            stage = (
                "Preparing document"
                if completed_pages == total_pages
                else f"Reading PDF pages {completed_pages}/{total_pages}"
            )
            with self.pdf_open_lock:
                status = self.pdf_open_status.get(token)
                if status and not status["done"]:
                    status.update(progress=progress, stage=stage)

        try:
            result = self._load_pdf(path, update_progress)
        except Exception as error:
            with self.pdf_open_lock:
                status = self.pdf_open_status[token]
                status.update(done=True, error=str(error), stage="Could not open PDF")
                if self.pdf_open_token == token:
                    self.pdf_open_token = None
            return
        with self.pdf_open_lock:
            status = self.pdf_open_status[token]
            status.update(progress=100.0, done=True, result=result, stage="PDF ready")
            if self.pdf_open_token == token:
                self.pdf_open_token = None

    def get_pdf_open_progress(self, token: str) -> dict[str, Any]:
        with self.pdf_open_lock:
            status = self.pdf_open_status.get(token)
            if status is None:
                raise ValueError("The PDF loading operation could not be found.")
            return dict(status)

    def _load_pdf(
        self,
        path: Path,
        progress: Callable[[int, int], None] | None = None,
    ) -> dict[str, Any]:
        pages, styles = extract_pdf(str(path), progress)
        self.pages, self.styles = pages, styles
        self.pdf_path = path.resolve()
        self.saved_text_path = None
        self.filter_options = {}
        self.filter_undo.clear()
        self.filter_redo.clear()
        self.section_edits.clear()
        self.document_undo.clear()
        self.document_redo.clear()
        document = self.get_section(0)
        return {
            "cancelled": False,
            "name": path.name,
            **document,
            "styles": self.styles,
        }

    def _restore_session_state(self, saved: dict[str, Any]) -> dict[str, Any]:
        ui_state = saved.get("ui", {})
        if not isinstance(ui_state, dict):
            raise ValueError("Saved application state is invalid.")
        filter_options = saved.get("filterOptions", {})
        if not isinstance(filter_options, dict):
            raise ValueError("Saved PDF filters are invalid.")
        self.filter_options = _normalize_filter_options(filter_options)
        self.filter_undo.clear()
        self.filter_redo.clear()
        path_value = saved.get("pdfPath")
        document = None
        name = "Untitled document"
        if path_value:
            path = Path(str(path_value)).expanduser()
            if not path.is_file():
                raise ValueError(f'The last PDF could not be found: "{path}".')
            self.pages, self.styles = extract_pdf(str(path))
            self.pdf_path = path.resolve()
            name = path.name
            edits = saved.get("sectionEdits", {})
            if not isinstance(edits, dict):
                raise ValueError("Saved PDF edits are invalid.")
            self.section_edits = {
                int(index): value
                for index, value in edits.items()
                if str(index).isdigit()
                and isinstance(value, dict)
                and 0 <= int(index) * PAGES_PER_SECTION < len(self.pages)
            }
            section_count = (len(self.pages) + PAGES_PER_SECTION - 1) // PAGES_PER_SECTION
            section_index = min(max(int(saved.get("sectionIndex", 0)), 0), section_count - 1)
            document = self.get_section(section_index)
        else:
            self.pages = []
            self.styles = []
            self.pdf_path = None
            self.section_edits.clear()
        plain_document = saved.get("plainDocument", {})
        if not isinstance(plain_document, dict):
            plain_document = {}
        return {
            "name": name,
            "document": document,
            "styles": self.styles,
            "ui": ui_state,
            "plainDocument": plain_document,
        }

    def persist_session_state(self, snapshot: dict[str, Any]) -> dict[str, bool]:
        if not isinstance(snapshot, dict):
            raise ValueError("Application state must be an object.")
        settings = _read_app_settings()
        if settings.get("continueWhereLeftOff", True) is False:
            return {"saved": False}

        ui_state = snapshot.get("ui", {})
        current_document = snapshot.get("currentDocument", {})
        if not isinstance(ui_state, dict) or not isinstance(current_document, dict):
            raise ValueError("Application state snapshot is invalid.")
        filter_options = _normalize_filter_options(
            ui_state.get("filterOptions", self.filter_options)
        )
        self.filter_options = filter_options
        section_index = max(0, int(ui_state.get("sectionIndex", 0)))
        if self.pages:
            self.update_section(
                section_index,
                str(current_document.get("text", "")),
                current_document.get("runs", []),
                current_document.get("pageBreaks", []),
            )
        session_state = {
            "pdfPath": str(self.pdf_path) if self.pdf_path else None,
            "filterOptions": filter_options,
            "sectionIndex": section_index,
            "sectionEdits": {str(index): value for index, value in self.section_edits.items()},
            "ui": ui_state,
            "plainDocument": {
                "text": str(current_document.get("text", "")) if not self.pages else "",
                "runs": current_document.get("runs", []) if not self.pages else [],
                "pageBreaks": current_document.get("pageBreaks", []) if not self.pages else [],
            },
        }
        _write_app_settings(sessionState=session_state)
        return {"saved": True}

    def save_filter_profile(self, options: dict[str, Any]) -> dict[str, Any]:
        if not self.window:
            raise RuntimeError("The application window is not ready.")
        profile = _normalize_filter_options(options)
        destination = _dialog_path(self.window.create_file_dialog(
            webview.FileDialog.SAVE,
            save_filename="text-reader-filters.json",
            file_types=("JSON files (*.json)",),
        ))
        if not destination:
            return {"cancelled": True}
        destination = destination.with_suffix(".json")
        _write_json_file(destination, profile)
        return {"cancelled": False, "path": str(destination)}

    def load_filter_profile(self) -> dict[str, Any]:
        if not self.window:
            raise RuntimeError("The application window is not ready.")
        path = _dialog_path(self.window.create_file_dialog(
            webview.FileDialog.OPEN,
            allow_multiple=False,
            file_types=("JSON files (*.json)",),
        ))
        if not path:
            return {"cancelled": True}
        try:
            profile = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise ValueError(f"Could not load filter settings: {error}") from error
        if not isinstance(profile, dict):
            raise ValueError("Filter settings JSON must contain an object.")
        return {"cancelled": False, **_normalize_filter_options(profile)}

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
            "previewPage": self._page_preview(start_page),
            "sectionIndex": section_index,
            "sectionCount": (len(self.pages) + PAGES_PER_SECTION - 1) // PAGES_PER_SECTION,
        }

    def _page_preview(self, page_index: int) -> dict[str, Any]:
        page = self.pages[page_index]
        return {
            "pageNumber": page_index + 1,
            "width": page["width"],
            "height": page["height"],
            "chars": page["chars"],
        }

    def get_page_preview(self, page_number: int) -> dict[str, Any]:
        if not isinstance(page_number, int) or isinstance(page_number, bool):
            raise ValueError("PDF page number must be an integer.")
        if page_number < 1 or page_number > len(self.pages):
            raise ValueError("The requested page is outside the PDF.")
        return self._page_preview(page_number - 1)

    def update_section(
        self,
        section_index: int,
        text: str,
        runs: list[dict[str, Any]],
        page_breaks: list[int],
    ) -> dict[str, bool]:
        start_page, page_count = self._section_bounds(section_index)
        page_end = start_page + page_count
        has_saved_edit = section_index in self.section_edits
        previous_document = self.get_section(section_index)
        normalized_breaks = sorted(
            {int(offset) for offset in page_breaks if isinstance(offset, int) and 0 < offset < len(text)}
        )
        if (
            not has_saved_edit
            and previous_document["text"] == text
            and previous_document["runs"] == runs
            and previous_document["pageBreaks"] == normalized_breaks
        ):
            return {"saved": True}
        if (
            previous_document["text"] != text
            or previous_document["runs"] != runs
            or previous_document["pageBreaks"] != normalized_breaks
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
            "pageBreaks": normalized_breaks,
            "pageStart": start_page,
            "pageEnd": page_end,
            "totalPages": len(self.pages),
            "pagesPerSection": PAGES_PER_SECTION,
        }
        return {"saved": True}

    @staticmethod
    def _restore_edited_run_geometry(
        document: dict[str, Any], original_document: dict[str, Any]
    ) -> dict[str, Any]:
        original_runs = original_document.get("runs") or []
        if not original_runs:
            return document

        matcher = difflib.SequenceMatcher(
            None,
            original_document["text"],
            document["text"],
            autojunk=True,
        )
        aligned_runs = []
        for run in document.get("runs") or []:
            if all(key in run for key in ("top", "bottom", "pageHeight")):
                aligned_runs.append(run)
                continue
            best_match = None
            best_length = 0
            for original_start, edited_start, length in matcher.get_matching_blocks():
                edited_end = edited_start + length
                overlap_start = max(int(run["start"]), edited_start)
                overlap_end = min(int(run["end"]), edited_end)
                if overlap_end <= overlap_start:
                    continue
                source_start = original_start + overlap_start - edited_start
                source_end = source_start + overlap_end - overlap_start
                for original_run in original_runs:
                    # Text may have been edited/reformatted, so matching geometry by
                    # identical font IDs is too strict. Match the surviving text span.
                    if not all(key in original_run for key in ("top", "bottom", "pageHeight")):
                        continue
                    original_overlap = min(source_end, int(original_run["end"])) - max(
                        source_start, int(original_run["start"])
                    )
                    if original_overlap > best_length:
                        best_match = original_run
                        best_length = original_overlap
            aligned_runs.append({**run, **{
                key: best_match[key]
                for key in ("page", "top", "bottom", "pageHeight")
                if best_match is not None and key in best_match
            }})
        return {**document, "runs": aligned_runs}

    @staticmethod
    def _filter_edited_section_styles(
        document: dict[str, Any], options: dict[str, Any]
    ) -> dict[str, Any]:
        text = document["text"]
        normalized_options = _normalize_filter_options(options)
        selected_styles = set(normalized_options["selectedStyles"])
        include_only = normalized_options["styleMode"] == "include"
        excluded_styles: set[str] = set()
        if selected_styles and not include_only:
            excluded_styles = selected_styles
        elif selected_styles and include_only:
            all_run_styles = {run.get("id") for run in (document.get("runs") or []) if run.get("id")}
            excluded_styles = all_run_styles - selected_styles
        header = normalized_options["headerHeight"]
        footer = normalized_options["footerHeight"]

        def should_remove_run(run: dict[str, Any]) -> bool:
            if run.get("id") in excluded_styles:
                return True
            try:
                top = float(run["top"])
                bottom = float(run["bottom"])
                page_height = float(run["pageHeight"])
            except (KeyError, TypeError, ValueError):
                return False
            return top < header or bottom > page_height - footer

        runs = document.get("runs") or []
        removed_ranges = sorted(
            (
                max(0, int(run["start"])),
                min(len(text), int(run["end"])),
            )
            for run in runs
            if should_remove_run(run)
            and int(run["end"]) > 0
            and int(run["start"]) < len(text)
        )

        merged_ranges: list[tuple[int, int]] = []
        for start, end in removed_ranges:
            if end <= start:
                continue
            if merged_ranges and start <= merged_ranges[-1][1]:
                merged_ranges[-1] = (merged_ranges[-1][0], max(merged_ranges[-1][1], end))
            else:
                merged_ranges.append((start, end))
        if not merged_ranges:
            return document

        kept_ranges: list[tuple[int, int, int]] = []
        source_cursor = 0
        output_cursor = 0
        for start, end in merged_ranges:
            if start > source_cursor:
                kept_ranges.append((source_cursor, start, output_cursor))
                output_cursor += start - source_cursor
            source_cursor = max(source_cursor, end)
        if source_cursor < len(text):
            kept_ranges.append((source_cursor, len(text), output_cursor))

        parts: list[str] = []
        output_runs: list[dict[str, Any]] = []
        for start, end, output_start in kept_ranges:
            parts.append(text[start:end])
            for run in runs:
                overlap_start = max(start, int(run["start"]))
                overlap_end = min(end, int(run["end"]))
                if overlap_end <= overlap_start:
                    continue
                adjusted_run = {
                    **run,
                    "start": output_start + overlap_start - start,
                    "end": output_start + overlap_end - start,
                }
                if (
                    output_runs
                    and output_runs[-1]["end"] == adjusted_run["start"]
                    and output_runs[-1].get("id") == adjusted_run.get("id")
                ):
                    output_runs[-1]["end"] = adjusted_run["end"]
                else:
                    output_runs.append(adjusted_run)

        def mapped_offset(offset: int) -> int:
            removed_before = 0
            for start, end in merged_ranges:
                if offset <= start:
                    break
                removed_before += min(offset, end) - start
                if offset <= end:
                    break
            return max(0, offset - removed_before)

        return {
            **document,
            "text": "".join(parts),
            "runs": output_runs,
            "pageBreaks": sorted(
                {mapped_offset(offset) for offset in (document.get("pageBreaks") or [])}
            ),
        }

    def discard_section(self, section_index: int) -> dict[str, Any]:
        start_page, page_count = self._section_bounds(section_index)
        del self.pages[start_page : start_page + page_count]
        total_pages = len(self.pages)
        section_count = (total_pages + PAGES_PER_SECTION - 1) // PAGES_PER_SECTION

        shifted_edits: dict[int, dict[str, Any]] = {}
        for old_index, document in self.section_edits.items():
            if old_index == section_index:
                continue
            new_index = old_index - 1 if old_index > section_index else old_index
            shifted_document = dict(document)
            if old_index > section_index:
                shifted_document["pageStart"] -= page_count
                shifted_document["pageEnd"] -= page_count
            shifted_document["totalPages"] = total_pages
            shifted_edits[new_index] = shifted_document
        self.section_edits = shifted_edits

        style_counts: dict[tuple[str, float], int] = {}
        for page in self.pages:
            for char in page["chars"]:
                key = (str(char["font"]), float(char["size"]))
                style_counts[key] = style_counts.get(key, 0) + 1
        self.styles = [
            {"id": f"{font}|{size:g}", "font": font, "size": size, "count": count}
            for (font, size), count in sorted(
                style_counts.items(), key=lambda item: (-item[0][1], item[0][0])
            )
        ]
        self.document_undo.clear()
        self.document_redo.clear()
        self.filter_undo.clear()
        self.filter_redo.clear()

        if not section_count:
            self.section_edits.clear()
            return {
                "text": "",
                "runs": [],
                "pageBreaks": [],
                "pageStart": 0,
                "pageEnd": 0,
                "totalPages": 0,
                "pagesPerSection": PAGES_PER_SECTION,
                "sectionIndex": 0,
                "sectionCount": 0,
                "styles": self.styles,
            }
        next_index = min(section_index, section_count - 1)
        return {**self.get_section(next_index), "styles": self.styles}

    def apply_filters(self, options: dict[str, Any], section_index: int = 0) -> dict[str, Any]:
        if not self.pages:
            raise ValueError("Open a PDF before applying filters.")
        self._section_bounds(section_index)
        previous_options = self.filter_options
        self.filter_undo.append(
            {
                "options": copy.deepcopy(self.filter_options),
                "edits": copy.deepcopy(self.section_edits),
            }
        )
        if len(self.filter_undo) > 100:
            self.filter_undo.pop(0)
        self.filter_redo.clear()
        self.filter_options = _normalize_filter_options(options)
        updated_edits = {}
        for index, document in self.section_edits.items():
            if not all(
                all(key in run for key in ("top", "bottom", "pageHeight"))
                for run in (document.get("runs") or [])
            ):
                page_start, page_count = self._section_bounds(index)
                original_document = filter_pdf_document(
                    self.pages,
                    self.styles,
                    previous_options,
                    page_start,
                    page_count,
                )
                document = self._restore_edited_run_geometry(document, original_document)
            updated_edits[index] = self._filter_edited_section_styles(document, self.filter_options)
        self.section_edits = updated_edits
        self.document_undo.clear()
        self.document_redo.clear()
        return {**self.get_section(section_index), "filterOptions": copy.deepcopy(self.filter_options)}

    def undo_filter_change(self, section_index: int = 0) -> dict[str, Any]:
        if not self.filter_undo:
            return {"changed": False}
        self._section_bounds(section_index)
        self.filter_redo.append(
            {
                "options": copy.deepcopy(self.filter_options),
                "edits": copy.deepcopy(self.section_edits),
            }
        )
        previous = self.filter_undo.pop()
        self.filter_options = previous["options"]
        self.section_edits = previous["edits"]
        self.document_undo.clear()
        self.document_redo.clear()
        return {
            "changed": True,
            "editedSections": sorted(self.section_edits),
            "filterOptions": copy.deepcopy(self.filter_options),
            **self.get_section(section_index),
        }

    def redo_filter_change(self, section_index: int = 0) -> dict[str, Any]:
        if not self.filter_redo:
            return {"changed": False}
        self._section_bounds(section_index)
        self.filter_undo.append(
            {
                "options": copy.deepcopy(self.filter_options),
                "edits": copy.deepcopy(self.section_edits),
            }
        )
        if len(self.filter_undo) > 100:
            self.filter_undo.pop(0)
        following = self.filter_redo.pop()
        self.filter_options = following["options"]
        self.section_edits = following["edits"]
        self.document_undo.clear()
        self.document_redo.clear()
        return {
            "changed": True,
            "editedSections": sorted(self.section_edits),
            "filterOptions": copy.deepcopy(self.filter_options),
            **self.get_section(section_index),
        }

    def get_document_text(self) -> dict[str, str]:
        if not self.pages:
            raise ValueError("Open a PDF before saving or narrating a document.")
        sections = []
        section_count = (len(self.pages) + PAGES_PER_SECTION - 1) // PAGES_PER_SECTION
        for section_index in range(section_count):
            sections.append(self.get_section(section_index)["text"])
        return {"text": "\n\n".join(text for text in sections if text)}

    def get_document_text_from_section(
        self, section_index: int, character_offset: int
    ) -> dict[str, Any]:
        if not self.pages:
            raise ValueError("Open a PDF before narrating a document.")
        self._section_bounds(section_index)
        sections = [
            self.get_section(index)
            for index in range((len(self.pages) + PAGES_PER_SECTION - 1) // PAGES_PER_SECTION)
        ]
        document_parts: list[str] = []
        section_offsets: list[dict[str, Any]] = []
        current_offset = 0
        start_offset: int | None = None
        for index, section in enumerate(sections):
            section_text = section["text"]
            if not section_text:
                if index == section_index:
                    start_offset = current_offset
                continue
            if document_parts:
                current_offset += 2
            if index == section_index:
                start_offset = current_offset + min(max(0, character_offset), len(section_text))
            document_parts.append(section_text)
            section_offsets.append(
                {
                    "sectionIndex": index,
                    "start": current_offset,
                    "end": current_offset + len(section_text),
                    "pageStart": section["pageStart"],
                    "pageBreaks": section["pageBreaks"],
                    "localStart": (
                        min(max(0, character_offset), len(section_text))
                        if index == section_index
                        else 0
                    ),
                }
            )
            current_offset += len(section_text)
        document_text = "\n\n".join(document_parts)
        if start_offset is None:
            start_offset = len(document_text)
        return {
            "text": document_text[start_offset:],
            "sectionOffsets": [
                {
                    **entry,
                    "start": max(0, entry["start"] - start_offset),
                    "end": max(0, entry["end"] - start_offset),
                }
                for entry in section_offsets
                if entry["end"] >= start_offset
            ],
        }

    def find_document(
        self, query: str, regex: bool = False, match_case: bool = False
    ) -> dict[str, Any]:
        if not query:
            return {"matches": []}
        flags = re.MULTILINE | (0 if match_case else re.IGNORECASE)
        expression = re.compile(query if regex else re.escape(query), flags)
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
        match_case: bool = False,
    ) -> dict[str, Any]:
        if not self.pages:
            raise ValueError("Open a PDF before replacing text across the document.")
        if not query:
            return {"count": 0, "sections": [], "start": 0, "end": 0}
        flags = re.MULTILINE | (0 if match_case else re.IGNORECASE)
        expression = re.compile(query if regex else re.escape(query), flags)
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
            path = _dialog_path(self.window.create_file_dialog(
                webview.FileDialog.SAVE,
                save_filename=Path(suggested_name).name,
                file_types=("Text files (*.txt)",),
            ))
            if not path:
                return {"cancelled": True}
            path = Path(path).with_suffix(".txt")
        path.write_text(text, encoding="utf-8")
        self.saved_text_path = path
        return {"cancelled": False, "path": str(path)}

    def save_audio(
        self, text: str, voice_id: str, rate: int, pitch: float, suggested_name: str = "narration.mp3"
    ) -> dict[str, Any]:
        if voice_id != IVONA_VOICE_ID:
            raise ValueError("This application is configured to use IVONA Ricardo only.")
        if not self.window:
            raise RuntimeError("The application window is not ready.")
        path = _dialog_path(self.window.create_file_dialog(
            webview.FileDialog.SAVE,
            save_filename=Path(suggested_name).with_suffix(".mp3").name,
            file_types=("MP3 files (*.mp3)",),
        ))
        if not path:
            return {"cancelled": True}
        destination = Path(path).with_suffix(".mp3")
        _build_audio(text, voice_id, int(rate), float(pitch), destination)
        return {"cancelled": False, "path": str(destination)}

    def choose_video_thumbnail(self) -> dict[str, Any]:
        if not self.window:
            raise RuntimeError("The application window is not ready.")
        path = _dialog_path(self.window.create_file_dialog(
            webview.FileDialog.OPEN,
            allow_multiple=False,
            file_types=(
                "Image files (*.png;*.jpg;*.jpeg;*.webp;*.bmp)",
            ),
        ))
        if not path:
            return {"cancelled": True}
        thumbnail = _video_thumbnail_data_uri(str(path))
        if not thumbnail:
            raise FileNotFoundError(f"The selected thumbnail was not found: {path}")
        _write_app_settings(videoThumbnailPath=str(path.resolve()))
        return {"cancelled": False, "thumbnail": thumbnail}

    def get_video_thumbnail(self) -> dict[str, str | None]:
        settings = _read_app_settings()
        return {
            "thumbnail": _video_thumbnail_data_uri(settings.get("videoThumbnailPath")),
        }

    def start_video_export(
        self,
        text: str,
        voice_id: str,
        rate: int,
        pitch: float,
        suggested_name: str = "narration.mp4",
    ) -> dict[str, Any]:
        if voice_id != IVONA_VOICE_ID:
            raise ValueError("This application is configured to use IVONA Ricardo only.")
        if not text.strip():
            raise ValueError("Add or load text before exporting video.")
        if not self.window:
            raise RuntimeError("The application window is not ready.")
        settings = _read_app_settings()
        thumbnail_value = settings.get("videoThumbnailPath")
        thumbnail = Path(str(thumbnail_value)).expanduser() if thumbnail_value else None
        if not thumbnail or not thumbnail.is_file():
            raise ValueError("Choose a video thumbnail before exporting MP4.")

        with self.audio_export_lock:
            if self.audio_export_token:
                status = self.audio_export_status.get(self.audio_export_token, {})
                if not status.get("done"):
                    raise RuntimeError("An audio or video export is already in progress.")
            self.audio_export_status = {
                key: value
                for key, value in self.audio_export_status.items()
                if not value.get("done")
            }
            token = uuid.uuid4().hex
            self.audio_export_token = token
            self.audio_export_status[token] = {
                "progress": 0.0,
                "stage": "Choose a destination",
                "done": False,
                "error": None,
                "path": None,
            }

        try:
            path = _dialog_path(self.window.create_file_dialog(
                webview.FileDialog.SAVE,
                save_filename=Path(suggested_name).with_suffix(".mp4").name,
                file_types=("MP4 video files (*.mp4)",),
            ))
        except Exception:
            with self.audio_export_lock:
                self.audio_export_status.pop(token, None)
                if self.audio_export_token == token:
                    self.audio_export_token = None
            raise
        if not path:
            with self.audio_export_lock:
                self.audio_export_status[token].update(done=True, stage="Export cancelled")
                if self.audio_export_token == token:
                    self.audio_export_token = None
            return {"cancelled": True}

        destination = Path(path).with_suffix(".mp4")
        with self.audio_export_lock:
            self.audio_export_status[token].update(
                stage="Starting export",
                path=str(destination),
            )
        worker = threading.Thread(
            target=self._run_video_export,
            args=(token, text, voice_id, int(rate), float(pitch), thumbnail, destination),
            daemon=True,
        )
        try:
            worker.start()
        except RuntimeError as error:
            with self.audio_export_lock:
                self.audio_export_status[token].update(done=True, error=str(error))
                if self.audio_export_token == token:
                    self.audio_export_token = None
            raise
        return {"cancelled": False, "token": token}

    def start_audio_export(
        self,
        text: str,
        voice_id: str,
        rate: int,
        pitch: float,
        suggested_name: str = "narration.mp3",
    ) -> dict[str, Any]:
        if voice_id != IVONA_VOICE_ID:
            raise ValueError("This application is configured to use IVONA Ricardo only.")
        if not text.strip():
            raise ValueError("Add or load text before exporting audio.")
        if not self.window:
            raise RuntimeError("The application window is not ready.")
        with self.audio_export_lock:
            if self.audio_export_token:
                status = self.audio_export_status.get(self.audio_export_token, {})
                if not status.get("done"):
                    raise RuntimeError("An MP3 export is already in progress.")
            self.audio_export_status = {
                key: value
                for key, value in self.audio_export_status.items()
                if not value.get("done")
            }
            token = uuid.uuid4().hex
            self.audio_export_token = token
            self.audio_export_status[token] = {
                "progress": 0.0,
                "stage": "Choose a destination",
                "done": False,
                "error": None,
                "path": None,
            }

        try:
            path = _dialog_path(self.window.create_file_dialog(
                webview.FileDialog.SAVE,
                save_filename=Path(suggested_name).with_suffix(".mp3").name,
                file_types=("MP3 files (*.mp3)",),
            ))
        except Exception:
            with self.audio_export_lock:
                self.audio_export_status.pop(token, None)
                if self.audio_export_token == token:
                    self.audio_export_token = None
            raise
        if not path:
            with self.audio_export_lock:
                self.audio_export_status[token] = {
                    **self.audio_export_status[token],
                    "done": True,
                    "stage": "Export cancelled",
                }
                if self.audio_export_token == token:
                    self.audio_export_token = None
            return {"cancelled": True}

        destination = Path(path).with_suffix(".mp3")
        with self.audio_export_lock:
            self.audio_export_status[token] = {
                **self.audio_export_status[token],
                "stage": "Starting export",
                "path": str(destination),
            }
        worker = threading.Thread(
            target=self._run_audio_export,
            args=(token, text, voice_id, int(rate), float(pitch), destination),
            daemon=True,
        )
        try:
            worker.start()
        except RuntimeError as error:
            with self.audio_export_lock:
                self.audio_export_status[token] = {
                    **self.audio_export_status[token],
                    "done": True,
                    "error": str(error),
                }
                if self.audio_export_token == token:
                    self.audio_export_token = None
            raise
        return {"cancelled": False, "token": token}

    def _run_audio_export(
        self,
        token: str,
        text: str,
        voice_id: str,
        rate: int,
        pitch: float,
        destination: Path,
    ) -> None:
        self._run_media_export(
            token, text, voice_id, rate, pitch, destination, "mp3"
        )

    def _run_video_export(
        self,
        token: str,
        text: str,
        voice_id: str,
        rate: int,
        pitch: float,
        thumbnail: Path,
        destination: Path,
    ) -> None:
        self._run_media_export(
            token, text, voice_id, rate, pitch, destination, "mp4", thumbnail
        )

    def _run_media_export(
        self,
        token: str,
        text: str,
        voice_id: str,
        rate: int,
        pitch: float,
        destination: Path,
        media_format: str,
        thumbnail: Path | None = None,
    ) -> None:
        def update_progress(progress: float, stage: str) -> None:
            with self.audio_export_lock:
                status = self.audio_export_status.get(token)
                if status and not status["done"]:
                    status["progress"] = max(
                        float(status["progress"]), min(99.5, float(progress))
                    )
                    status["stage"] = stage

        try:
            if media_format == "mp4":
                if thumbnail is None:
                    raise ValueError("Choose a video thumbnail before exporting MP4.")
                _build_video(
                    text, voice_id, rate, pitch, thumbnail, destination, update_progress
                )
            else:
                _build_audio(text, voice_id, rate, pitch, destination, update_progress)
        except Exception as error:
            with self.audio_export_lock:
                status = self.audio_export_status[token]
                status.update(done=True, error=str(error), stage="Export failed")
                if self.audio_export_token == token:
                    self.audio_export_token = None
            return
        with self.audio_export_lock:
            status = self.audio_export_status[token]
            status.update(progress=100.0, done=True, stage="Export complete")
            if self.audio_export_token == token:
                self.audio_export_token = None

    def get_audio_export_progress(self, token: str) -> dict[str, Any]:
        with self.audio_export_lock:
            status = self.audio_export_status.get(token)
            if status is None:
                raise ValueError("The media export job could not be found.")
            return dict(status)

    def preview_audio(self, text: str, voice_id: str, rate: int, pitch: float) -> dict[str, bool]:
        if voice_id != IVONA_VOICE_ID:
            raise ValueError("This application is configured to use IVONA Ricardo only.")
        if not text.strip():
            raise ValueError("Add or load text before playing a preview.")
        self.stop_preview()
        with tempfile.NamedTemporaryFile(prefix="text-reader-preview-", suffix=".wav", delete=False) as file:
            audio_path = Path(file.name)
        self.preview_request_id += 1
        request_id = self.preview_request_id
        self.preview_audio_path = audio_path
        self.preview_preparing = True
        self.preview_error = None
        self.preview_paused = False
        self.preview_reading_start = 0
        self.preview_reading_end = 0
        self.preview_reading_started_at = 0.0
        self.preview_reading_duration = 0.0
        self.preview_reading_paused_offset = 0
        self.preview_reading_word_offsets = []
        self.preview_reading_elapsed_before_pause = 0.0
        worker = threading.Thread(
            target=self._prepare_preview_audio,
            args=(request_id, text, voice_id, int(rate), float(pitch), audio_path),
            daemon=True,
        )
        worker.start()
        return {"started": True}

    def _prepare_preview_audio(
        self,
        request_id: int,
        text: str,
        voice_id: str,
        rate: int,
        pitch: float,
        audio_path: Path,
    ) -> None:
        try:
            if sys.platform.startswith("linux"):
                self._prepare_streaming_preview(
                    request_id, text, voice_id, rate, pitch, audio_path
                )
                return
            _build_wav(text, voice_id, rate, audio_path, pitch)
            if request_id != self.preview_request_id:
                audio_path.unlink(missing_ok=True)
                return
            with wave.open(str(audio_path), "rb") as audio:
                duration = audio.getnframes() / audio.getframerate()

            players: list[list[str]] = []
            if sys.platform == "darwin":
                afplay = shutil.which("afplay")
                if afplay:
                    players.append([afplay, str(audio_path)])
            elif sys.platform.startswith("linux"):
                ffplay = shutil.which("ffplay")
                if ffplay:
                    players.append(
                        [ffplay, "-nodisp", "-autoexit", "-loglevel", "error", "-i", str(audio_path)]
                    )
            else:
                ffplay = shutil.which("ffplay")
                if ffplay:
                    players.append(
                        [ffplay, "-nodisp", "-autoexit", "-loglevel", "error", "-i", str(audio_path)]
                    )

            player_error = ""
            for command in players:
                try:
                    process = subprocess.Popen(
                        command,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.PIPE,
                        stdin=subprocess.PIPE if sys.platform.startswith("linux") else subprocess.DEVNULL,
                    )
                except OSError as error:
                    player_error = str(error)
                    continue
                time.sleep(0.1)
                if process.poll() is None or process.returncode == 0:
                    if request_id != self.preview_request_id:
                        if process.poll() is None:
                            process.terminate()
                            process.wait()
                        audio_path.unlink(missing_ok=True)
                        return
                    self.preview_process = process
                    self.preview_audio_path = audio_path
                    self.preview_paused = False
                    self.preview_preparing = False
                    self.preview_reading_start = 0
                    self.preview_reading_end = len(text)
                    self.preview_reading_duration = duration
                    self.preview_reading_started_at = time.monotonic()
                    self.preview_reading_paused_offset = 0
                    self.preview_reading_word_offsets = _speech_word_offsets(
                        text, 0, len(text), duration
                    )
                    threading.Thread(target=self._cleanup_preview_process, args=(process, audio_path), daemon=True).start()
                    return
                _, error = process.communicate()
                if process.returncode:
                    player_error = error.decode(errors="replace").strip()

            if sys.platform.startswith("win"):
                try:
                    import winsound

                    winsound.PlaySound(
                        str(audio_path),
                        winsound.SND_FILENAME | winsound.SND_ASYNC,
                    )
                except (ImportError, RuntimeError) as error:
                    player_error = str(error)
                else:
                    if request_id != self.preview_request_id:
                        winsound.PlaySound(None, 0)
                        audio_path.unlink(missing_ok=True)
                        return
                    self.preview_audio_path = audio_path
                    self.preview_native = True
                    self.preview_preparing = False
                    self.preview_deadline = time.monotonic() + duration
                    self.preview_reading_start = 0
                    self.preview_reading_end = len(text)
                    self.preview_reading_duration = duration
                    self.preview_reading_started_at = time.monotonic()
                    self.preview_reading_paused_offset = 0
                    self.preview_reading_word_offsets = _speech_word_offsets(
                        text, 0, len(text), duration
                    )
                    cleanup = threading.Timer(
                        duration + 1, self._cleanup_native_preview, args=(audio_path,)
                    )
                    cleanup.daemon = True
                    cleanup.start()
                    return

            supported = "FFplay with audio output enabled" if sys.platform.startswith("linux") else (
                "afplay" if sys.platform == "darwin" else "FFplay or Windows audio playback"
            )
            detail = f" {player_error}" if player_error else ""
            raise RuntimeError(f"Audio preview could not start. Install or enable {supported}.{detail}")
        except Exception as error:
            audio_path.unlink(missing_ok=True)
            if request_id == self.preview_request_id:
                self.preview_preparing = False
                self.preview_audio_path = None
                self.preview_error = str(error)

    def _prepare_streaming_preview(
        self,
        request_id: int,
        text: str,
        voice_id: str,
        rate: int,
        pitch: float,
        audio_path: Path,
    ) -> None:
        ffplay = shutil.which("ffplay")
        if not ffplay:
            raise RuntimeError("FFplay is required for Linux audio preview.")
        if abs(pitch - 1.0) > 0.01 and not shutil.which("ffmpeg"):
            raise RuntimeError("FFmpeg is required to adjust pitch during preview.")
        if voice_id != IVONA_VOICE_ID:
            raise ValueError("This application is configured to use IVONA Ricardo only.")

        items = _narration_stream_items_with_offsets(text)
        player: subprocess.Popen[bytes] | None = None
        playback_complete = False
        stream_channels: int | None = None
        stream_sample_rate: int | None = None
        audio_queue: queue.Queue[tuple[str, Any, int, int]] = queue.Queue(maxsize=2)
        producer_cancelled = threading.Event()

        def verify_active() -> None:
            if request_id != self.preview_request_id:
                raise RuntimeError("Narration was cancelled.")

        def write_audio(data: bytes) -> None:
            verify_active()
            if not data:
                return
            if not player or not player.stdin or player.poll() is not None:
                raise RuntimeError("FFplay stopped while narration was streaming.")
            channels = stream_channels or 1
            sample_rate = stream_sample_rate or 22050
            frames_per_packet = max(1, sample_rate // 10)
            bytes_per_packet = frames_per_packet * channels * 2
            started_at = time.monotonic()
            for packet_index, start in enumerate(range(0, len(data), bytes_per_packet)):
                verify_active()
                target_time = started_at + packet_index * frames_per_packet / sample_rate
                delay = target_time - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                try:
                    player.stdin.write(data[start : start + bytes_per_packet])
                    player.stdin.flush()
                except (BrokenPipeError, OSError) as error:
                    raise RuntimeError(f"Could not stream narration to FFplay: {error}") from error

        def write_silence(duration: float, channels: int, sample_rate: int) -> None:
            bytes_per_frame = channels * 2
            remaining_frames = int(duration * sample_rate)
            silence = bytes(8192 * bytes_per_frame)
            while remaining_frames:
                frames = min(8192, remaining_frames)
                write_audio(silence[: frames * bytes_per_frame])
                remaining_frames -= frames

        def publish(
            kind: str, value: Any, start_offset: int = 0, end_offset: int = 0
        ) -> bool:
            while (
                request_id == self.preview_request_id
                and not producer_cancelled.is_set()
            ):
                try:
                    audio_queue.put((kind, value, start_offset, end_offset), timeout=0.1)
                    return True
                except queue.Full:
                    continue
            return False

        def produce_audio() -> None:
            try:
                for kind, value, start_offset, end_offset in items:
                    if request_id != self.preview_request_id or producer_cancelled.is_set():
                        return
                    if kind == "pause":
                        if not publish(kind, value, start_offset, end_offset):
                            return
                        continue
                    output_path = self._synthesize_warm_voice_chunk(
                        str(value), rate, request_id, producer_cancelled
                    )
                    if not publish(kind, output_path, start_offset, end_offset):
                        output_path.unlink(missing_ok=True)
                        return
                publish("done", None)
            except Exception as error:
                publish("error", error)

        try:
            verify_active()
            self._ensure_wine_voice_bridge()
            producer = threading.Thread(target=produce_audio, daemon=True)
            producer.start()
            pending_pause = 0.0
            while True:
                verify_active()
                try:
                    kind, value, start_offset, end_offset = audio_queue.get(timeout=0.1)
                except queue.Empty:
                    continue
                if kind == "done":
                    break
                if kind == "error":
                    raise value
                if kind == "pause":
                    pending_pause += float(value)
                    if player:
                        if stream_channels is None or stream_sample_rate is None:
                            raise RuntimeError("The audio stream format is unavailable.")
                        write_silence(float(value), stream_channels, stream_sample_rate)
                        pending_pause = 0.0
                    self.preview_reading_start = start_offset
                    self.preview_reading_end = start_offset
                    self.preview_reading_started_at = 0.0
                    self.preview_reading_duration = 0.0
                    self.preview_reading_paused_offset = start_offset
                    self.preview_reading_word_offsets = [(0.0, start_offset)]
                    continue

                output_path = Path(value)
                playable_path = output_path
                try:
                    with wave.open(str(output_path), "rb") as source:
                        channels = source.getnchannels()
                        sample_width = source.getsampwidth()
                        sample_rate = source.getframerate()
                        if sample_width != 2:
                            raise RuntimeError(
                                "IVONA must produce 16-bit PCM audio for streaming playback."
                            )
                        if stream_channels is not None and (
                            channels != stream_channels or sample_rate != stream_sample_rate
                        ):
                            raise RuntimeError(
                                "IVONA produced incompatible audio formats between speech chunks."
                            )
                        stream_channels = channels
                        stream_sample_rate = sample_rate

                    if abs(pitch - 1.0) > 0.01:
                        verify_active()
                        playable_path = output_path.with_name(
                            f"{output_path.stem}-pitch.wav"
                        )
                        result = subprocess.run(
                            [
                                shutil.which("ffmpeg") or "ffmpeg",
                                "-y",
                                "-loglevel",
                                "error",
                                "-i",
                                str(output_path),
                                "-af",
                                f"asetrate={sample_rate}*{pitch:.3f},aresample={sample_rate},atempo={1 / pitch:.5f}",
                                "-c:a",
                                "pcm_s16le",
                                str(playable_path),
                            ],
                            capture_output=True,
                            text=True,
                            check=False,
                        )
                        if result.returncode:
                            raise RuntimeError(
                                result.stderr.strip() or "FFmpeg could not adjust preview pitch."
                            )

                    if not player:
                        verify_active()
                        player = subprocess.Popen(
                            [
                                ffplay,
                                "-nodisp",
                                "-autoexit",
                                "-loglevel",
                                "error",
                                "-probesize",
                                "32",
                                "-analyzeduration",
                                "0",
                                "-f",
                                "s16le",
                                "-ar",
                                str(sample_rate),
                                "-ch_layout",
                                (
                                    "mono"
                                    if channels == 1
                                    else "stereo"
                                    if channels == 2
                                    else f"{channels}c"
                                ),
                                "-i",
                                "pipe:0",
                            ],
                            stdin=subprocess.PIPE,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE,
                        )
                        if request_id != self.preview_request_id:
                            raise RuntimeError("Narration was cancelled.")
                        self.preview_process = player
                        self.preview_audio_path = audio_path
                        self.preview_paused = False
                        self.preview_preparing = False
                        if pending_pause:
                            write_silence(pending_pause, channels, sample_rate)
                            pending_pause = 0.0

                    with wave.open(str(playable_path), "rb") as source:
                        if (
                            source.getnchannels() != channels
                            or source.getsampwidth() != sample_width
                            or source.getframerate() != sample_rate
                        ):
                            raise RuntimeError(
                                "IVONA produced incompatible audio formats between speech chunks."
                            )
                        chunk_duration = source.getnframes() / source.getframerate()
                        self.preview_reading_start = start_offset
                        self.preview_reading_end = end_offset
                        self.preview_reading_duration = chunk_duration
                        self.preview_reading_started_at = time.monotonic()
                        self.preview_reading_paused_offset = start_offset
                        self.preview_reading_elapsed_before_pause = 0.0
                        self.preview_reading_word_offsets = _speech_word_offsets(
                            str(value), start_offset, end_offset, chunk_duration
                        )
                        write_audio(source.readframes(source.getnframes()))
                finally:
                    output_path.unlink(missing_ok=True)
                    if playable_path != output_path:
                        playable_path.unlink(missing_ok=True)

            verify_active()
            if player and player.stdin:
                player.stdin.close()
            if player:
                return_code = player.wait()
                if return_code:
                    player_error = (
                        player.stderr.read().decode(errors="replace").strip()
                        if player.stderr
                        else ""
                    )
                    detail = f" {player_error}" if player_error else ""
                    raise RuntimeError(
                        f"FFplay could not finish narration playback "
                        f"(exit code {return_code}).{detail}"
                    )
            playback_complete = True
        finally:
            producer_cancelled.set()
            if player and player.stdin and not player.stdin.closed:
                try:
                    player.stdin.close()
                except (BrokenPipeError, OSError, ValueError):
                    pass
            if player and player.poll() is None:
                player.terminate()
                try:
                    player.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    player.kill()
                    player.wait()
            audio_path.unlink(missing_ok=True)
            if self.preview_process is player:
                self.preview_process = None
                self.preview_audio_path = None
                self.preview_paused = False
            if request_id == self.preview_request_id:
                self.preview_preparing = False
                if playback_complete:
                    self.preview_error = None
                    self.preview_reading_started_at = 0.0

    def _cleanup_preview_process(self, process: subprocess.Popen[bytes], audio_path: Path) -> None:
        process.wait()
        audio_path.unlink(missing_ok=True)
        if self.preview_process is process:
            self.preview_process = None
            self.preview_audio_path = None
            self.preview_paused = False
            self.preview_preparing = False

    def _cleanup_native_preview(self, audio_path: Path) -> None:
        audio_path.unlink(missing_ok=True)
        if self.preview_audio_path == audio_path:
            self.preview_native = False
            self.preview_audio_path = None

    def is_preview_playing(self) -> dict[str, Any]:
        if self.preview_native and time.monotonic() >= self.preview_deadline:
            self.preview_native = False
        process_playing = bool(self.preview_process and self.preview_process.poll() is None)
        status = {
            "playing": self.preview_native or process_playing,
            "paused": process_playing and self.preview_paused,
            "preparing": self.preview_preparing,
            "error": self.preview_error,
            "readingOffset": (
                self._preview_reading_offset()
                if self.preview_native or process_playing
                else None
            ),
        }
        self.preview_error = None
        return status

    def pause_preview(self) -> dict[str, bool]:
        process = self.preview_process
        if not process or process.poll() is not None or not process.stdin:
            raise RuntimeError("The current audio player does not support pausing.")
        if not self.preview_paused:
            self.preview_reading_paused_offset = self._preview_reading_offset()
            self.preview_reading_elapsed_before_pause = (
                max(0.0, time.monotonic() - self.preview_reading_started_at)
                if self.preview_reading_started_at
                else 0.0
            )
            try:
                if sys.platform.startswith("linux"):
                    os.kill(process.pid, signal.SIGSTOP)
                else:
                    process.stdin.write(b"p")
                    process.stdin.flush()
            except (BrokenPipeError, OSError, ProcessLookupError) as error:
                raise RuntimeError(f"Could not pause audio playback: {error}") from error
            self.preview_paused = True
        return {"paused": True}

    def resume_preview(self) -> dict[str, bool]:
        process = self.preview_process
        if not process or process.poll() is not None or not process.stdin:
            raise RuntimeError("There is no paused audio playback to resume.")
        if self.preview_paused:
            if self.preview_reading_started_at:
                self.preview_reading_started_at = (
                    time.monotonic() - self.preview_reading_elapsed_before_pause
                )
            try:
                if sys.platform.startswith("linux"):
                    os.kill(process.pid, signal.SIGCONT)
                else:
                    process.stdin.write(b"p")
                    process.stdin.flush()
            except (BrokenPipeError, OSError, ProcessLookupError) as error:
                raise RuntimeError(f"Could not resume audio playback: {error}") from error
            self.preview_paused = False
        return {"paused": False}

    def stop_preview(self) -> dict[str, bool]:
        self.preview_request_id += 1
        was_preparing = self.preview_preparing
        process = self.preview_process
        if process and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        self.preview_process = None
        if self.preview_native:
            import winsound

            winsound.PlaySound(None, 0)
        self.preview_native = False
        self.preview_deadline = 0.0
        self.preview_paused = False
        self.preview_preparing = False
        self.preview_error = None
        self.preview_reading_started_at = 0.0
        self.preview_reading_start = 0
        self.preview_reading_end = 0
        self.preview_reading_duration = 0.0
        self.preview_reading_paused_offset = 0
        self.preview_reading_word_offsets = []
        self.preview_reading_elapsed_before_pause = 0.0
        if self.preview_audio_path and not was_preparing:
            self.preview_audio_path.unlink(missing_ok=True)
            self.preview_audio_path = None
        elif was_preparing:
            self.preview_audio_path = None
        return {"stopped": True}

    def _preview_reading_offset(self) -> int:
        if self.preview_paused:
            return self.preview_reading_paused_offset
        if not self.preview_reading_started_at or self.preview_reading_duration <= 0:
            return self.preview_reading_start
        elapsed = max(0.0, time.monotonic() - self.preview_reading_started_at)
        offset = self.preview_reading_start
        for word_time, word_offset in self.preview_reading_word_offsets:
            if elapsed < word_time:
                break
            offset = word_offset
        return offset

    def save_pronunciations(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        if not self.window:
            raise RuntimeError("The application window is not ready.")
        clean_items = _normalize_pronunciations(items)
        destination = _dialog_path(self.window.create_file_dialog(
            webview.FileDialog.SAVE,
            save_filename="pronunciations.json",
            file_types=("JSON files (*.json)",),
        ))
        if not destination:
            return {"cancelled": True}
        destination = destination.with_suffix(".json")
        _write_json_file(destination, clean_items)
        _write_json_file(PRONUNCIATIONS_PATH, clean_items)
        return {"cancelled": False, "path": str(destination)}

    def load_pronunciations(self) -> dict[str, Any]:
        if not self.window:
            raise RuntimeError("The application window is not ready.")
        path = _dialog_path(self.window.create_file_dialog(
            webview.FileDialog.OPEN,
            allow_multiple=False,
            file_types=("JSON files (*.json)",),
        ))
        if not path:
            return {"cancelled": True}
        try:
            items = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise ValueError(f"Could not load pronunciation dictionary: {error}") from error
        clean_items = _normalize_pronunciations(items)
        _write_json_file(PRONUNCIATIONS_PATH, clean_items)
        return {"cancelled": False, "pronunciations": clean_items}


def _normalize_pronunciations(items: Any) -> list[dict[str, Any]]:
    if not isinstance(items, list):
        raise ValueError("Pronunciation data must be a JSON list.")
    seen: set[tuple[bool, str]] = set()
    clean_items = []
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("Each pronunciation entry must be an object.")
        keyword = str(item.get("keyword", ""))
        pronounce = str(item.get("pronounce", ""))
        regex = item.get("regex", False)
        if not keyword:
            raise ValueError("Each pronunciation needs a word or pattern.")
        if not isinstance(regex, bool):
            raise ValueError("The pronunciation regex property must be true or false.")
        if regex:
            try:
                re.compile(keyword)
            except re.error as error:
                raise ValueError(f'Invalid regular expression "{keyword}": {error}') from error
        key = (regex, keyword)
        if key in seen:
            raise ValueError(f'The pronunciation word "{keyword}" is duplicated.')
        seen.add(key)
        clean_items.append(
            {
                "keyword": keyword,
                "pronounce": pronounce,
                "activated": bool(item.get("activated", True)),
                "regex": regex,
            }
        )
    return clean_items


def main() -> None:
    parser = argparse.ArgumentParser(description="AudioBooker")
    parser.add_argument(
        "--setup-ivona-wine",
        action="store_true",
        help="Create and verify an application-specific Wine prefix for IVONA Ricardo.",
    )
    parser.add_argument(
        "--source-wine-prefix",
        help="Existing configured Wine prefix to copy (defaults to ~/wine-balabolka).",
    )
    arguments = parser.parse_args()
    if arguments.setup_ivona_wine:
        if IVONA_WINE_PREFIX.exists():
            print(f"Using existing application Wine prefix: {IVONA_WINE_PREFIX}")
        else:
            prefix = setup_ivona_wine_prefix(arguments.source_wine_prefix)
            print(f"Created application Wine prefix: {prefix}")
        available, note = _wine_ivona_status(stage_voice_files=True)
        if not available:
            print(f"IVONA Ricardo is not ready: {note}", file=sys.stderr)
            raise SystemExit(1)
        print("IVONA Ricardo SAPI5 is ready for preview and MP3 export.")
        return

    DATA_ROOT.mkdir(parents=True, exist_ok=True)
    api = DesktopApi()
    icon_name = "icon.ico" if sys.platform == "win32" else "icon.svg"
    window = webview.create_window(
        "AudioBooker",
        str(WEB_ROOT / "index.html"),
        js_api=api,
        min_size=(960, 680),
        width=1280,
        height=850,
        background_color="#101114",
    )
    api.window = window
    try:
        webview.start(
            debug=os.environ.get("TEXT_READER_DEBUG") == "1",
            icon=str(APP_ROOT / "assets" / icon_name),
        )
    finally:
        api.close()


if __name__ == "__main__":
    main()
