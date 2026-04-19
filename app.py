import os
import tempfile
from pathlib import Path

import streamlit as st

from reduce_ppt_size import (
    QUALITY_PRESETS,
    analyze_ppt_media,
    bytes_to_mb,
    file_size_mb,
    reduce_by_target_mb,
    rewrite_pptx_once,
)


st.set_page_config(page_title="PPT Size Reducer", page_icon="📉", layout="centered")

st.title("PPT Size Reducer")
st.caption("Upload a .pptx file, reduce embedded images and videos, and download the compressed presentation.")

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
        scale_value = st.slider("Scale (0.10-1.00)", min_value=0.10, max_value=1.00, value=0.85, step=0.01)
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

compress_clicked = st.button("Compress PPT", type="primary", disabled=uploaded is None)

if compress_clicked and uploaded is not None:
    with st.spinner("Compressing your presentation..."):
        with tempfile.TemporaryDirectory(prefix="ppt_ui_") as tmpdir:
            input_path = os.path.join(tmpdir, uploaded.name)
            output_name = f"{Path(uploaded.name).stem}_compressed.pptx"
            output_path = os.path.join(tmpdir, output_name)

            with open(input_path, "wb") as f:
                f.write(uploaded.getbuffer())

            original_mb = file_size_mb(input_path)
            media_stats = analyze_ppt_media(input_path)

            try:
                if mode == "By quality":
                    _, final_mb = rewrite_pptx_once(
                        input_path=input_path,
                        output_path=output_path,
                        quality=int(quality_value),
                        scale=float(scale_value),
                    )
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
                        "Media analysis: "
                        f"{media_stats.compressible_files}/{media_stats.total_media_files} media files "
                        "are supported for recompression."
                    )
                    st.write(
                        "Breakdown: "
                        f"{media_stats.image_files} image file(s) "
                        f"({bytes_to_mb(media_stats.image_bytes):.2f} MB), "
                        f"{media_stats.video_files} video file(s) "
                        f"({bytes_to_mb(media_stats.video_bytes):.2f} MB)."
                    )

                with open(output_path, "rb") as f:
                    output_bytes = f.read()

                st.download_button(
                    label="Download compressed PPT",
                    data=output_bytes,
                    file_name=output_name,
                    mime="application/vnd.openxmlformats-officedocument.presentationml.presentation",
                )
            except Exception as exc:
                st.error(f"Compression failed: {exc}")
