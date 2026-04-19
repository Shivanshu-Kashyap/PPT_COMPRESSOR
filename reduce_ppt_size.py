#!/usr/bin/env python3
"""
Reduce PPTX file size by recompressing images in ppt/media.

Modes:
1) By quality: choose preset (low/medium/high) or a numeric value 1-95.
2) By MB: choose a target size (MB). The script iteratively lowers quality
   and then optionally scales images down until the target is met or limits
   are reached.

Note:
- This script edits image assets inside the PPTX zip package.
- Slide content and layout remain intact.
- Best results happen when presentations contain large JPEG/PNG images.
"""

from __future__ import annotations

import argparse
import io
import os
import shutil
import subprocess
import tempfile
import uuid
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from typing import Dict, Iterable, List, Tuple

from PIL import Image

from conversion_utils import ffmpeg_available


QUALITY_PRESETS: Dict[str, int] = {
    "low": 45,
    "medium": 65,
    "high": 82,
}

SCALE_PRESETS: Dict[str, float] = {
    "low": 0.65,
    "medium": 0.8,
    "high": 0.95,
}

IMAGE_EXTS = {".jpg", ".jpeg", ".png"}
VIDEO_EXTS = {".mp4", ".mov", ".m4v"}
ProgressCallback = Callable[[int, str], None]


@dataclass
class CompressionResult:
    filename: str
    original_size: int
    new_size: int
    changed: bool


@dataclass
class MediaAnalysis:
    total_media_files: int
    total_media_bytes: int
    compressible_files: int
    compressible_bytes: int
    image_files: int
    image_bytes: int
    video_files: int
    video_bytes: int
    noncompressible_files: int
    noncompressible_bytes: int


def file_size_mb(path: str) -> float:
    return os.path.getsize(path) / (1024 * 1024)


def bytes_to_mb(size_bytes: int) -> float:
    return size_bytes / (1024 * 1024)


def emit_progress(callback: ProgressCallback | None, percent: int, message: str) -> None:
    if callback is None:
        return
    callback(max(0, min(100, int(percent))), message)


def analyze_ppt_media(input_path: str) -> MediaAnalysis:
    total_media_files = 0
    total_media_bytes = 0
    compressible_files = 0
    compressible_bytes = 0
    image_files = 0
    image_bytes = 0
    video_files = 0
    video_bytes = 0

    with zipfile.ZipFile(input_path, "r") as zin:
        for info in zin.infolist():
            if not info.filename.lower().startswith("ppt/media/"):
                continue
            total_media_files += 1
            total_media_bytes += info.file_size

            ext = os.path.splitext(info.filename.lower())[1]
            if ext in IMAGE_EXTS:
                image_files += 1
                image_bytes += info.file_size
                compressible_files += 1
                compressible_bytes += info.file_size
            elif ext in VIDEO_EXTS:
                video_files += 1
                video_bytes += info.file_size
                compressible_files += 1
                compressible_bytes += info.file_size

    noncompressible_files = total_media_files - compressible_files
    noncompressible_bytes = total_media_bytes - compressible_bytes

    return MediaAnalysis(
        total_media_files=total_media_files,
        total_media_bytes=total_media_bytes,
        compressible_files=compressible_files,
        compressible_bytes=compressible_bytes,
        image_files=image_files,
        image_bytes=image_bytes,
        video_files=video_files,
        video_bytes=video_bytes,
        noncompressible_files=noncompressible_files,
        noncompressible_bytes=noncompressible_bytes,
    )


def target_mb_to_bytes(target_mb: float) -> int:
    return int(round(target_mb * 1024 * 1024))


def pad_file_to_exact_size(path: str, target_bytes: int) -> bool:
    current_size = os.path.getsize(path)
    if current_size > target_bytes:
        return False
    if current_size == target_bytes:
        return True

    diff = target_bytes - current_size
    chunk = b"\x00" * 65536
    with open(path, "ab") as f:
        while diff > 0:
            write_len = min(diff, len(chunk))
            f.write(chunk[:write_len])
            diff -= write_len
    return True


def parse_quality(value: str) -> int:
    value_lower = value.lower().strip()
    if value_lower in QUALITY_PRESETS:
        return QUALITY_PRESETS[value_lower]

    try:
        quality = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            "quality must be low/medium/high or an integer 1-95"
        ) from exc

    if not 1 <= quality <= 95:
        raise argparse.ArgumentTypeError("quality must be between 1 and 95")
    return quality


def clamp_dimension(value: int) -> int:
    return max(1, int(round(value)))


def temp_root_dir() -> str:
    candidates = [
        os.path.join(tempfile.gettempdir(), "ppt_size_reducer"),
        os.path.join(os.getcwd(), ".tmp_work"),
    ]
    last_error: OSError | None = None
    for root in candidates:
        try:
            os.makedirs(root, exist_ok=True)
            return root
        except OSError as exc:
            last_error = exc

    if last_error is not None:
        raise last_error
    raise OSError("Could not create a writable temporary directory")


def create_temp_workdir(prefix: str) -> str:
    path = os.path.join(temp_root_dir(), f"{prefix}{uuid.uuid4().hex}")
    os.makedirs(path, exist_ok=True)
    return path


def compress_jpeg(image: Image.Image, quality: int, scale: float) -> bytes:
    img = image.convert("RGB")
    if scale < 0.999:
        width = clamp_dimension(img.width * scale)
        height = clamp_dimension(img.height * scale)
        img = img.resize((width, height), Image.Resampling.LANCZOS)

    out = io.BytesIO()
    img.save(out, format="JPEG", quality=quality, optimize=True, progressive=True)
    return out.getvalue()


def compress_png(image: Image.Image, quality: int, scale: float) -> bytes:
    img = image
    if scale < 0.999:
        width = clamp_dimension(img.width * scale)
        height = clamp_dimension(img.height * scale)
        img = img.resize((width, height), Image.Resampling.LANCZOS)

    # Map quality range 1-95 to a palette range that gets more aggressive at
    # lower quality values. This helps target-based mode keep reducing when
    # presentations contain many PNG screenshots or exported assets.
    colors = int(16 + (quality / 95.0) * 240)
    colors = max(8, min(256, colors))

    if img.mode == "P":
        quantized = img
    elif img.mode in ("1", "L", "LA"):
        quantized = img.convert("P", palette=Image.Palette.ADAPTIVE, colors=colors)
    else:
        has_alpha = "A" in img.getbands()
        if has_alpha:
            rgba = img.convert("RGBA")
            # Pillow does not support MEDIANCUT for RGBA images.
            quantized = rgba.quantize(
                colors=colors,
                method=Image.Quantize.FASTOCTREE,
            )
        else:
            rgb = img.convert("RGB")
            quantized = rgb.quantize(
                colors=colors,
                method=Image.Quantize.MEDIANCUT,
            )

    out = io.BytesIO()
    quantized.save(out, format="PNG", optimize=True, compress_level=9)
    return out.getvalue()


def quality_to_video_crf(quality: int) -> int:
    # Lower "quality" input should produce more aggressive compression.
    normalized = (quality - 1) / 94.0
    return int(round(34 - normalized * 12))


def compress_video_bytes(data: bytes, ext: str, quality: int, scale: float) -> bytes | None:
    if not ffmpeg_available():
        return None

    suffix = ext if ext in VIDEO_EXTS else ".mp4"
    crf = quality_to_video_crf(quality)
    audio_bitrate = "64k" if quality <= 35 else "96k"
    scale_filter = "scale=trunc(iw/2)*2:trunc(ih/2)*2"
    if scale < 0.999:
        scale_filter = (
            f"scale=trunc(iw*{scale}/2)*2:trunc(ih*{scale}/2)*2"
        )

    tmpdir = create_temp_workdir("ppt_video_")
    try:
        input_path = os.path.join(tmpdir, f"input{suffix}")
        output_path = os.path.join(tmpdir, "output.mp4")

        with open(input_path, "wb") as f:
            f.write(data)

        command = [
            "ffmpeg",
            "-y",
            "-i",
            input_path,
            "-vf",
            scale_filter,
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            str(crf),
            "-movflags",
            "+faststart",
            "-c:a",
            "aac",
            "-b:a",
            audio_bitrate,
            output_path,
        ]
        completed = subprocess.run(
            command,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if completed.returncode != 0 or not os.path.exists(output_path):
            return None

        with open(output_path, "rb") as f:
            candidate = f.read()
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    if len(candidate) >= len(data):
        return None
    return candidate


def recompress_media_entry(
    name: str,
    data: bytes,
    quality: int,
    scale: float,
) -> CompressionResult:
    ext = os.path.splitext(name.lower())[1]
    changed = False
    new_data = data

    try:
        with Image.open(io.BytesIO(data)) as image:
            if ext in (".jpg", ".jpeg"):
                candidate = compress_jpeg(image, quality, scale)
                if len(candidate) < len(data):
                    new_data = candidate
                    changed = True
            elif ext == ".png":
                candidate = compress_png(image, quality, scale)
                if len(candidate) < len(data):
                    new_data = candidate
                    changed = True
    except Exception:
        # Keep original media if PIL cannot decode/encode safely.
        pass

    return CompressionResult(
        filename=name,
        original_size=len(data),
        new_size=len(new_data),
        changed=changed,
    )


def rewrite_pptx(
    input_path: str,
    output_path: str,
    quality: int,
    scale: float,
) -> Tuple[List[CompressionResult], float]:
    results: List[CompressionResult] = []

    with zipfile.ZipFile(input_path, "r") as zin, zipfile.ZipFile(
        output_path, "w", zipfile.ZIP_DEFLATED
    ) as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)

            if info.filename.lower().startswith("ppt/media/"):
                result = recompress_media_entry(info.filename, data, quality, scale)
                results.append(result)
                if result.changed:
                    data = zin.read(info.filename)
                    # Regenerate media from result to avoid reprocessing.
                    recompressed = recompress_media_entry(
                        info.filename, data, quality, scale
                    )
                    if recompressed.changed and recompressed.new_size < len(data):
                        # Re-open and save exactly once into output archive.
                        with Image.open(io.BytesIO(data)) as image:
                            ext = os.path.splitext(info.filename.lower())[1]
                            if ext in (".jpg", ".jpeg"):
                                data = compress_jpeg(image, quality, scale)
                            elif ext == ".png":
                                data = compress_png(image, quality, scale)

            zout.writestr(info, data)

    return results, file_size_mb(output_path)


def rewrite_pptx_once(
    input_path: str,
    output_path: str,
    quality: int,
    scale: float,
    progress_callback: ProgressCallback | None = None,
    progress_base: int = 0,
    progress_span: int = 100,
    status_prefix: str = "",
) -> Tuple[List[CompressionResult], float]:
    results: List[CompressionResult] = []

    emit_progress(
        progress_callback,
        progress_base,
        f"{status_prefix}Opening PowerPoint package.".strip(),
    )
    with zipfile.ZipFile(input_path, "r") as zin, zipfile.ZipFile(
        output_path, "w", zipfile.ZIP_DEFLATED
    ) as zout:
        infos = zin.infolist()
        media_infos = [
            info for info in infos if info.filename.lower().startswith("ppt/media/")
        ]
        total_media = len(media_infos)
        processed_media = 0

        for info in infos:
            data = zin.read(info.filename)

            if info.filename.lower().startswith("ppt/media/"):
                ext = os.path.splitext(info.filename.lower())[1]
                try:
                    candidate = None
                    if ext in IMAGE_EXTS:
                        with Image.open(io.BytesIO(data)) as image:
                            if ext in (".jpg", ".jpeg"):
                                candidate = compress_jpeg(image, quality, scale)
                            elif ext == ".png":
                                candidate = compress_png(image, quality, scale)
                    elif ext in VIDEO_EXTS:
                        candidate = compress_video_bytes(data, ext, quality, scale)

                    if candidate is not None and len(candidate) < len(data):
                        results.append(
                            CompressionResult(
                                filename=info.filename,
                                original_size=len(data),
                                new_size=len(candidate),
                                changed=True,
                            )
                        )
                        data = candidate
                    else:
                        results.append(
                            CompressionResult(
                                filename=info.filename,
                                original_size=len(data),
                                new_size=len(data),
                                changed=False,
                            )
                        )
                except Exception:
                    results.append(
                        CompressionResult(
                            filename=info.filename,
                            original_size=len(data),
                            new_size=len(data),
                            changed=False,
                        )
                    )

                processed_media += 1
                detail = f"{processed_media}/{total_media} media items checked"
                percent = progress_base + int((processed_media / max(1, total_media)) * progress_span)
                emit_progress(
                    progress_callback,
                    percent,
                    f"{status_prefix}{detail}.".strip(),
                )

            zout.writestr(info, data)

    emit_progress(
        progress_callback,
        progress_base + progress_span,
        f"{status_prefix}Packaging compressed PowerPoint.".strip(),
    )
    return results, file_size_mb(output_path)


def iter_parameter_candidates(media_stats: MediaAnalysis) -> Iterable[Tuple[int, float]]:
    if media_stats.video_files > 0:
        # Keep video-heavy decks responsive by trying a short ladder from
        # light compression to progressively stronger settings.
        yield from [
            (82, 1.00),
            (70, 0.92),
            (58, 0.84),
            (46, 0.72),
            (34, 0.60),
            (24, 0.50),
            (16, 0.42),
        ]
        return

    yield from [
        (90, 1.00),
        (82, 0.92),
        (74, 0.84),
        (66, 0.76),
        (58, 0.68),
        (50, 0.60),
        (42, 0.52),
        (34, 0.45),
        (26, 0.38),
        (18, 0.30),
        (10, 0.20),
        (5, 0.16),
    ]


def reduce_by_target_mb(
    input_path: str,
    output_path: str,
    target_mb: float,
    progress_callback: ProgressCallback | None = None,
) -> Tuple[int, float, bool, bool]:
    tmpdir = create_temp_workdir("ppt_reduce_")
    try:
        emit_progress(progress_callback, 5, "Inspecting PowerPoint media.")
        media_stats = analyze_ppt_media(input_path)
        best_smallest_path = os.path.join(tmpdir, "best_smallest.pptx")
        best_smallest_size = float("inf")
        best_smallest_params = (QUALITY_PRESETS["high"], 1.0)
        candidates = list(iter_parameter_candidates(media_stats))

        for index, (quality, scale) in enumerate(candidates, start=1):
            trial_path = os.path.join(tmpdir, "trial.pptx")
            trial_start = 10 + int(((index - 1) / max(1, len(candidates))) * 78)
            trial_end = 10 + int((index / max(1, len(candidates))) * 78)
            _, size_mb = rewrite_pptx_once(
                input_path,
                trial_path,
                quality,
                scale,
                progress_callback=progress_callback,
                progress_base=trial_start,
                progress_span=max(1, trial_end - trial_start),
                status_prefix=f"Trial {index}/{len(candidates)}: ",
            )

            if size_mb < best_smallest_size:
                best_smallest_size = size_mb
                best_smallest_params = (quality, scale)
                shutil.copyfile(trial_path, best_smallest_path)

            # Candidates are ordered from lighter to stronger compression, so
            # the first one at or below target is the closest acceptable hit.
            if size_mb <= target_mb:
                emit_progress(progress_callback, 92, "Target reached. Preparing download.")
                shutil.copyfile(trial_path, output_path)
                exact_ok = pad_file_to_exact_size(output_path, target_mb_to_bytes(target_mb))
                emit_progress(progress_callback, 100, "Compression complete.")
                return quality, file_size_mb(output_path), exact_ok, True

        # If we can get at or below target, pad bytes to match exact target size.
        if best_smallest_size <= target_mb and os.path.exists(best_smallest_path):
            emit_progress(progress_callback, 92, "Target reached. Preparing download.")
            shutil.copyfile(best_smallest_path, output_path)
            exact_ok = pad_file_to_exact_size(output_path, target_mb_to_bytes(target_mb))
            emit_progress(progress_callback, 100, "Compression complete.")
            return best_smallest_params[0], file_size_mb(output_path), exact_ok, True

        if os.path.exists(best_smallest_path):
            shutil.copyfile(best_smallest_path, output_path)
        else:
            shutil.copyfile(input_path, output_path)

        emit_progress(progress_callback, 100, "Finished best-effort compression.")
        return best_smallest_params[0], best_smallest_size, False, False
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Reduce PPTX size by recompressing media files."
    )
    parser.add_argument("input", help="Path to input .pptx")
    parser.add_argument(
        "-o",
        "--output",
        required=True,
        help="Path to output .pptx",
    )

    mode_group = parser.add_mutually_exclusive_group(required=True)
    mode_group.add_argument(
        "--quality",
        type=parse_quality,
        help="Compression quality: low | medium | high | integer (1-95)",
    )
    mode_group.add_argument(
        "--target-mb",
        type=float,
        help="Target output size in MB (example: 8.5)",
    )

    parser.add_argument(
        "--scale",
        type=float,
        default=None,
        help="Optional image scale factor 0.1-1.0 (used in --quality mode)",
    )

    args = parser.parse_args()

    if not args.input.lower().endswith(".pptx"):
        raise SystemExit("Input file must be a .pptx")

    if args.target_mb is not None and args.target_mb <= 0:
        raise SystemExit("--target-mb must be greater than 0")

    if args.scale is not None and not (0.1 <= args.scale <= 1.0):
        raise SystemExit("--scale must be between 0.1 and 1.0")

    if not os.path.exists(args.input):
        raise SystemExit(f"Input file not found: {args.input}")

    os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)

    original_mb = file_size_mb(args.input)

    if args.target_mb is not None:
        used_quality, final_mb, exact_target_size, found_under_target = reduce_by_target_mb(
            args.input, args.output, args.target_mb
        )
        print(f"Original size : {original_mb:.2f} MB")
        print(f"Output size   : {final_mb:.2f} MB")
        print(f"Target size   : {args.target_mb:.2f} MB")
        print(f"Selected quality level approx: {used_quality}")
        if found_under_target and exact_target_size:
            print("Status        : Exact target size achieved.")
        elif found_under_target:
            print("Status        : Target hit but exact-size padding failed.")
        else:
            print("Status        : Could not reach target; saved smallest possible result.")
        print(f"Saved to      : {args.output}")
        return

    chosen_quality = args.quality
    if args.scale is not None:
        scale = args.scale
    else:
        # If preset names were used, keep an intuitive default scaling.
        scale = 1.0
        for preset_name, preset_quality in QUALITY_PRESETS.items():
            if chosen_quality == preset_quality:
                scale = SCALE_PRESETS[preset_name]
                break

    _, final_mb = rewrite_pptx_once(args.input, args.output, chosen_quality, scale)

    print(f"Original size : {original_mb:.2f} MB")
    print(f"Output size   : {final_mb:.2f} MB")
    print(f"Quality       : {chosen_quality}")
    print(f"Scale         : {scale:.2f}")
    print(f"Saved to      : {args.output}")


if __name__ == "__main__":
    main()
