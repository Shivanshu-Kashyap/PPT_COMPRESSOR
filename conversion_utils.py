import mimetypes
import os
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path


AUDIO_EXTS = {
    ".aac",
    ".flac",
    ".m4a",
    ".mp3",
    ".ogg",
    ".wav",
    ".wma",
}
VIDEO_EXTS = {
    ".avi",
    ".m4v",
    ".mkv",
    ".mov",
    ".mp4",
    ".mpeg",
    ".mpg",
    ".webm",
    ".wmv",
}
PRESENTATION_EXTS = {".ppt", ".pptx"}
PDF_EXTS = {".pdf"}
ProgressCallback = Callable[[int, str], None]


@dataclass(frozen=True)
class ConversionPreset:
    key: str
    label: str
    description: str
    output_ext: str
    category: str


PRESETS = {
    "ppt_to_pdf": ConversionPreset(
        key="ppt_to_pdf",
        label="PPT to PDF",
        description="Export PowerPoint decks to PDF.",
        output_ext=".pdf",
        category="office",
    ),
    "pdf_to_pptx": ConversionPreset(
        key="pdf_to_pptx",
        label="PDF to PPTX",
        description="Convert PDF pages into a PowerPoint deck.",
        output_ext=".pptx",
        category="office",
    ),
    "audio_to_mp3": ConversionPreset(
        key="audio_to_mp3",
        label="Audio to MP3",
        description="Convert WAV and other supported audio to MP3.",
        output_ext=".mp3",
        category="audio",
    ),
    "audio_to_wav": ConversionPreset(
        key="audio_to_wav",
        label="Audio to WAV",
        description="Convert MP3 and other supported audio to WAV.",
        output_ext=".wav",
        category="audio",
    ),
    "video_to_mp4": ConversionPreset(
        key="video_to_mp4",
        label="Video to MP4",
        description="Transcode common video formats to MP4.",
        output_ext=".mp4",
        category="video",
    ),
}


def ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None


def office_command() -> str | None:
    for candidate in ("soffice", "libreoffice"):
        resolved = shutil.which(candidate)
        if resolved:
            return resolved
    return None


def office_conversion_available() -> bool:
    return office_command() is not None


def available_presets() -> list[ConversionPreset]:
    presets: list[ConversionPreset] = []
    for preset in PRESETS.values():
        if preset.category in {"audio", "video"} and not ffmpeg_available():
            continue
        if preset.category == "office" and not office_conversion_available():
            continue
        presets.append(preset)
    return presets


def all_presets() -> list[ConversionPreset]:
    return list(PRESETS.values())


def guess_media_type(path: str) -> str:
    guessed, _ = mimetypes.guess_type(path)
    return guessed or "application/octet-stream"


def validate_input_for_preset(input_ext: str, preset_key: str) -> None:
    if preset_key == "ppt_to_pdf" and input_ext not in PRESENTATION_EXTS:
        raise ValueError("PPT to PDF requires a .ppt or .pptx input file.")
    if preset_key == "pdf_to_pptx" and input_ext not in PDF_EXTS:
        raise ValueError("PDF to PPTX requires a .pdf input file.")
    if preset_key in {"audio_to_mp3", "audio_to_wav"} and input_ext not in AUDIO_EXTS:
        raise ValueError("Audio conversion requires a supported audio file such as WAV or MP3.")
    if preset_key == "video_to_mp4" and input_ext not in VIDEO_EXTS:
        raise ValueError("Video to MP4 requires a supported video file.")


def emit_progress(callback: ProgressCallback | None, percent: int, message: str) -> None:
    if callback is None:
        return
    callback(max(0, min(100, int(percent))), message)


def convert_with_ffmpeg(
    input_path: str,
    output_path: str,
    preset_key: str,
    progress_callback: ProgressCallback | None = None,
) -> None:
    if not ffmpeg_available():
        raise RuntimeError("ffmpeg is not available in this runtime.")
    emit_progress(progress_callback, 25, "Preparing ffmpeg conversion.")

    if preset_key == "audio_to_mp3":
        command = [
            "ffmpeg",
            "-y",
            "-i",
            input_path,
            "-vn",
            "-codec:a",
            "libmp3lame",
            "-q:a",
            "2",
            output_path,
        ]
    elif preset_key == "audio_to_wav":
        command = [
            "ffmpeg",
            "-y",
            "-i",
            input_path,
            "-vn",
            "-acodec",
            "pcm_s16le",
            output_path,
        ]
    elif preset_key == "video_to_mp4":
        command = [
            "ffmpeg",
            "-y",
            "-i",
            input_path,
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "23",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-movflags",
            "+faststart",
            output_path,
        ]
    else:
        raise ValueError(f"Unsupported ffmpeg preset: {preset_key}")

    completed = subprocess.run(
        command,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if completed.returncode != 0 or not os.path.exists(output_path):
        raise RuntimeError("Conversion failed while running ffmpeg.")
    emit_progress(progress_callback, 90, "Finalizing converted file.")


def convert_with_office(
    input_path: str,
    output_dir: str,
    preset_key: str,
    progress_callback: ProgressCallback | None = None,
) -> str:
    command = office_command()
    if command is None:
        raise RuntimeError("LibreOffice is not available in this runtime.")
    emit_progress(progress_callback, 25, "Preparing office conversion.")

    input_name = Path(input_path).stem
    if preset_key == "ppt_to_pdf":
        target = "pdf"
        expected_path = os.path.join(output_dir, f"{input_name}.pdf")
    elif preset_key == "pdf_to_pptx":
        target = "pptx"
        expected_path = os.path.join(output_dir, f"{input_name}.pptx")
    else:
        raise ValueError(f"Unsupported office preset: {preset_key}")

    completed = subprocess.run(
        [
            command,
            "--headless",
            "--convert-to",
            target,
            "--outdir",
            output_dir,
            input_path,
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if completed.returncode != 0 or not os.path.exists(expected_path):
        raise RuntimeError("Conversion failed while running LibreOffice.")
    emit_progress(progress_callback, 90, "Finalizing converted file.")
    return expected_path


def convert_file(
    input_path: str,
    preset_key: str,
    output_dir: str,
    progress_callback: ProgressCallback | None = None,
) -> tuple[str, str]:
    input_ext = Path(input_path).suffix.lower()
    emit_progress(progress_callback, 10, "Validating file and conversion settings.")
    validate_input_for_preset(input_ext, preset_key)
    preset = PRESETS[preset_key]
    output_name = f"{Path(input_path).stem}{preset.output_ext}"
    output_path = os.path.join(output_dir, output_name)

    if preset.category in {"audio", "video"}:
        convert_with_ffmpeg(input_path, output_path, preset_key, progress_callback)
    else:
        output_path = convert_with_office(input_path, output_dir, preset_key, progress_callback)

    emit_progress(progress_callback, 100, "Conversion complete.")
    return output_path, guess_media_type(output_path)


def capability_summary() -> dict[str, bool]:
    return {
        "ffmpeg": ffmpeg_available(),
        "office": office_conversion_available(),
    }


def temp_upload_dir() -> str:
    root = os.path.join(tempfile.gettempdir(), "ppt_size_reducer_uploads")
    os.makedirs(root, exist_ok=True)
    return root
