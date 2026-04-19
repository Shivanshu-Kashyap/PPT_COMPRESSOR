import os
import tempfile
from pathlib import Path

import streamlit as st

from conversion_utils import all_presets, available_presets, capability_summary, convert_file
from reduce_ppt_size import (
    QUALITY_PRESETS,
    analyze_ppt_media,
    bytes_to_mb,
    file_size_mb,
    reduce_by_target_mb,
    rewrite_pptx_once,
)


st.set_page_config(page_title="PPT & Media Toolkit", page_icon="📉", layout="centered")

capabilities = capability_summary()
available_keys = {preset.key for preset in available_presets()}
all_preset_values = all_presets()

st.title("PPT & Media Toolkit")
st.caption("Reduce PowerPoint size or convert office, audio, and video files from one place.")
st.write(
    f"Runtime support: ffmpeg={'yes' if capabilities['ffmpeg'] else 'no'}, "
    f"office conversion={'yes' if capabilities['office'] else 'no'}."
)

tool_mode = st.radio("Tool", options=["Reduce PPT", "Convert file"], horizontal=True)

uploaded = None
download_label = "Download result"

if tool_mode == "Reduce PPT":
    uploaded = st.file_uploader("Upload PowerPoint (.pptx)", type=["pptx"])
    mode = st.radio(
        "Compression mode",
        options=["By quality", "By target size (MB)"],
        horizontal=True,
    )

    quality_value = None
    scale_value = None
    target_mb_value = None

    if mode == "By quality":
        preset_or_custom = st.selectbox("Quality option", ["low", "medium", "high", "custom"])
        if preset_or_custom == "custom":
            quality_value = st.slider("Quality (1-95)", min_value=1, max_value=95, value=60)
            scale_value = st.slider(
                "Scale (0.10-1.00)", min_value=0.10, max_value=1.00, value=0.85, step=0.01
            )
        else:
            quality_value = QUALITY_PRESETS[preset_or_custom]
            default_scale = {"low": 0.65, "medium": 0.80, "high": 0.95}[preset_or_custom]
            scale_value = st.slider(
                "Scale (0.10-1.00)",
                min_value=0.10,
                max_value=1.00,
                value=float(default_scale),
                step=0.01,
            )
    else:
        target_mb_value = st.number_input("Target size (MB)", min_value=0.1, value=8.0, step=0.1)
else:
    uploaded = st.file_uploader(
        "Upload file",
        type=[
            "ppt",
            "pptx",
            "pdf",
            "wav",
            "mp3",
            "m4a",
            "aac",
            "ogg",
            "flac",
            "wma",
            "mp4",
            "mov",
            "m4v",
            "avi",
            "mkv",
            "webm",
            "wmv",
            "mpeg",
            "mpg",
        ],
    )
    labels = [
        preset.label if preset.key in available_keys else f"{preset.label} (Unavailable here)"
        for preset in all_preset_values
    ]
    chosen_label = st.selectbox("Convert file to", labels)
    conversion_preset_key = next(
        preset.key for preset in all_preset_values if preset.label == chosen_label.replace(" (Unavailable here)", "")
    )
    if conversion_preset_key not in available_keys:
        st.warning("This conversion needs runtime tools that are not available in the current environment.")

action_clicked = st.button(
    "Compress PPT" if tool_mode == "Reduce PPT" else "Convert file",
    type="primary",
    disabled=uploaded is None,
)

if action_clicked and uploaded is not None:
    progress_bar = st.progress(0, text="Preparing your file...")
    status_placeholder = st.empty()

    def report_progress(percent: int, message: str) -> None:
        progress_bar.progress(percent, text=f"{percent}% done")
        status_placeholder.caption(message)

    with tempfile.TemporaryDirectory(prefix="ppt_ui_") as tmpdir:
        input_path = os.path.join(tmpdir, uploaded.name)

        with open(input_path, "wb") as f:
            f.write(uploaded.getbuffer())

        try:
            report_progress(5, "Upload received. Preparing processing workspace.")

            if tool_mode == "Reduce PPT":
                output_name = f"{Path(uploaded.name).stem}_compressed.pptx"
                output_path = os.path.join(tmpdir, output_name)
                original_mb = file_size_mb(input_path)
                media_stats = analyze_ppt_media(input_path)
                report_progress(10, "PowerPoint loaded. Inspecting media assets.")

                if mode == "By quality":
                    _, final_mb = rewrite_pptx_once(
                        input_path=input_path,
                        output_path=output_path,
                        quality=int(quality_value),
                        scale=float(scale_value),
                        progress_callback=report_progress,
                        progress_base=12,
                        progress_span=84,
                    )
                    report_progress(100, "Compression complete.")
                    st.success("Compression complete.")
                    st.write(f"Original size: {original_mb:.2f} MB")
                    st.write(f"Output size: {final_mb:.2f} MB")
                    st.write(f"Quality: {int(quality_value)}")
                    st.write(f"Scale: {float(scale_value):.2f}")
                else:
                    used_quality, final_mb, exact_target_size, found_under_target = reduce_by_target_mb(
                        input_path=input_path,
                        output_path=output_path,
                        target_mb=float(target_mb_value),
                        progress_callback=report_progress,
                    )
                    if found_under_target and exact_target_size:
                        st.success("Compression complete. Exact target size achieved.")
                    elif found_under_target:
                        st.warning("Compression reached target range, but exact-size padding failed.")
                    else:
                        st.error("Could not reach the requested target size. Showing smallest possible result.")
                        required_reduction = max(0.0, original_mb - float(target_mb_value))
                        max_theoretical_reduction = bytes_to_mb(media_stats.compressible_bytes)
                        st.info(
                            "This PPT has limited compressible image/video media. "
                            f"Needs {required_reduction:.2f} MB reduction, but only about "
                            f"{max_theoretical_reduction:.2f} MB is in supported image/video assets."
                        )
                    st.write(f"Original size: {original_mb:.2f} MB")
                    st.write(f"Output size: {final_mb:.2f} MB")
                    st.write(f"Target size: {float(target_mb_value):.2f} MB")
                    st.write(f"Selected quality (approx): {used_quality}")
                    st.write(
                        "Breakdown: "
                        f"{media_stats.image_files} image file(s) "
                        f"({bytes_to_mb(media_stats.image_bytes):.2f} MB), "
                        f"{media_stats.video_files} video file(s) "
                        f"({bytes_to_mb(media_stats.video_bytes):.2f} MB)."
                    )
            else:
                output_path, _ = convert_file(
                    input_path,
                    conversion_preset_key,
                    tmpdir,
                    progress_callback=report_progress,
                )
                output_name = os.path.basename(output_path)
                report_progress(100, "Conversion complete.")
                st.success("Conversion complete.")
                st.write(f"Input: {uploaded.name}")
                st.write(f"Output: {output_name}")

            with open(output_path, "rb") as f:
                output_bytes = f.read()

            st.download_button(
                label=download_label,
                data=output_bytes,
                file_name=output_name,
                mime="application/octet-stream",
            )
        except Exception as exc:
            progress_bar.progress(100, text="Processing stopped")
            status_placeholder.caption("The job stopped because an error occurred.")
            st.error(f"Processing failed: {exc}")
