import os
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, Response

from conversion_utils import (
    all_presets,
    available_presets,
    capability_summary,
    convert_file,
    office_conversion_available,
)
from reduce_ppt_size import (
    QUALITY_PRESETS,
    analyze_ppt_media,
    bytes_to_mb,
    ffmpeg_available,
    file_size_mb,
    reduce_by_target_mb,
    rewrite_pptx_once,
)


app = FastAPI(title="PPT Size Reducer")
JOB_STORE: dict[str, dict[str, Any]] = {}
JOB_LOCK = threading.Lock()


def create_job(filename: str, workflow: str) -> str:
    job_id = uuid.uuid4().hex
    with JOB_LOCK:
        JOB_STORE[job_id] = {
            "id": job_id,
            "filename": filename,
            "workflow": workflow,
            "state": "queued",
            "progress": 0,
            "message": "Upload received. Waiting to start.",
            "summary": "",
            "error": "",
            "media_type": "",
            "output_name": "",
            "output_path": "",
            "download_ready": False,
            "created_at": time.time(),
        }
    return job_id


def update_job(job_id: str, **changes: Any) -> None:
    with JOB_LOCK:
        job = JOB_STORE.get(job_id)
        if job is None:
            return
        job.update(changes)


def serialize_job(job_id: str) -> dict[str, Any] | None:
    with JOB_LOCK:
        job = JOB_STORE.get(job_id)
        if job is None:
            return None
        payload = dict(job)
    payload["download_url"] = f"/api/jobs/{job_id}/download" if payload["download_ready"] else ""
    return payload


def parse_quality_value(value: str) -> int:
    preset = QUALITY_PRESETS.get(value)
    if preset is not None:
        return preset
    return int(value)


def preset_options_markup() -> str:
    available_keys = {preset.key for preset in available_presets()}
    options: list[str] = []
    for preset in all_presets():
        disabled = " disabled" if preset.key not in available_keys else ""
        suffix = "" if preset.key in available_keys else " (Unavailable here)"
        options.append(
            f'<option value="{preset.key}"{disabled}>{preset.label}{suffix}</option>'
        )
    return "\n".join(options)


def run_job(
    job_id: str,
    *,
    filename: str,
    file_bytes: bytes,
    workflow: str,
    mode: str,
    target_mb: float,
    quality: str,
    scale: float,
    conversion_preset: str,
) -> None:
    tmpdir = tempfile.mkdtemp(prefix="ppt_job_")
    try:
        update_job(job_id, state="running", progress=3, message="Preparing workspace.")
        input_path = os.path.join(tmpdir, filename)
        with open(input_path, "wb") as f:
            f.write(file_bytes)

        def report_progress(percent: int, message: str) -> None:
            update_job(job_id, state="running", progress=percent, message=message)

        if workflow == "convert":
            report_progress(8, "Upload saved. Starting conversion.")
            output_path, media_type = convert_file(
                input_path,
                conversion_preset,
                tmpdir,
                progress_callback=report_progress,
            )
            output_name = os.path.basename(output_path)
            status_text = f"Converted {filename} to {output_name}."
        else:
            if not filename.lower().endswith(".pptx"):
                raise ValueError("PPT reduction requires a .pptx file.")

            output_name = f"{Path(filename).stem}_compressed.pptx"
            output_path = os.path.join(tmpdir, output_name)
            media_type = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
            original_mb = file_size_mb(input_path)
            media_stats = analyze_ppt_media(input_path)
            report_progress(8, "PowerPoint uploaded. Inspecting slides and media.")

            if mode == "quality":
                quality_value = parse_quality_value(quality)
                _, final_mb = rewrite_pptx_once(
                    input_path=input_path,
                    output_path=output_path,
                    quality=quality_value,
                    scale=scale,
                    progress_callback=report_progress,
                    progress_base=12,
                    progress_span=84,
                )
                status_text = (
                    f"Original: {original_mb:.2f} MB. "
                    f"Output: {final_mb:.2f} MB. "
                    f"Mode: quality {quality_value}, scale {scale:.2f}. "
                    f"Supported assets: {media_stats.image_files} image(s), {media_stats.video_files} video(s)."
                )
            else:
                used_quality, final_mb, _, found_under_target = reduce_by_target_mb(
                    input_path=input_path,
                    output_path=output_path,
                    target_mb=target_mb,
                    progress_callback=report_progress,
                )
                if found_under_target:
                    status_text = (
                        f"Original: {original_mb:.2f} MB. "
                        f"Output: {final_mb:.2f} MB for target {target_mb:.2f} MB. "
                        f"Selected quality approx: {used_quality}. "
                        f"Supported assets: {media_stats.image_files} image(s), {media_stats.video_files} video(s)."
                    )
                else:
                    status_text = (
                        f"Original: {original_mb:.2f} MB. "
                        f"Could not reach {target_mb:.2f} MB. "
                        f"Smallest result: {final_mb:.2f} MB. "
                        f"Supported image/video bytes: {bytes_to_mb(media_stats.compressible_bytes):.2f} MB."
                    )

        update_job(
            job_id,
            state="complete",
            progress=100,
            message="Ready to download.",
            summary=status_text,
            media_type=media_type,
            output_name=output_name,
            output_path=output_path,
            download_ready=True,
        )
    except Exception as exc:
        update_job(
            job_id,
            state="failed",
            progress=100,
            message="Processing failed.",
            error=str(exc),
        )


def render_page(message: str = "", tone: str = "info") -> str:
    colors = {
        "info": ("rgba(14, 35, 58, 0.82)", "#d9f3ff", "#5eead4"),
        "success": ("rgba(10, 48, 36, 0.84)", "#dcfce7", "#34d399"),
        "error": ("rgba(62, 17, 20, 0.86)", "#fee2e2", "#fb7185"),
    }
    bg, text, border = colors.get(tone, colors["info"])
    notice = ""
    if message:
        notice = (
            f"<div style='margin:22px 0 0;padding:16px 18px;border-radius:18px;"
            f"background:{bg};color:{text};border:1px solid {border};'>{message}</div>"
        )

    video_note = (
        "Video recompression is enabled."
        if ffmpeg_available()
        else "Video recompression is unavailable in this runtime, so only supported images will be reduced."
    )
    office_note = (
        "PPT and PDF conversion is enabled."
        if office_conversion_available()
        else "PPT and PDF conversion needs LibreOffice or PowerPoint in the runtime, so those options are disabled here."
    )

    return f"""
<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>PPT Size Reducer</title>
  <style>
    :root {{
      --bg: #f4efe7;
      --paper: rgba(255, 251, 245, 0.82);
      --paper-strong: rgba(255, 248, 239, 0.94);
      --ink: #1f2937;
      --muted: #5b6575;
      --line: rgba(71, 85, 105, 0.18);
      --accent: #d95d39;
      --accent-2: #f1a208;
      --accent-3: #127475;
      --shadow: 0 30px 80px rgba(31, 41, 55, 0.14);
      --radius-xl: 28px;
      --radius-lg: 20px;
      --radius-md: 16px;
      --radius-sm: 12px;
    }}
    * {{
      box-sizing: border-box;
    }}
    body {{
      margin: 0;
      min-height: 100vh;
      font-family: "Segoe UI", "Trebuchet MS", system-ui, sans-serif;
      color: var(--ink);
      background:
        radial-gradient(circle at top left, rgba(217, 93, 57, 0.16), transparent 30%),
        radial-gradient(circle at 85% 20%, rgba(18, 116, 117, 0.18), transparent 26%),
        linear-gradient(135deg, #f7f1e8 0%, #efe6d8 50%, #f7f3ec 100%);
    }}
    .wrap {{
      max-width: 1160px;
      margin: 0 auto;
      padding: 36px 24px 48px;
    }}
    .shell {{
      display: grid;
      grid-template-columns: 1.1fr 0.9fr;
      gap: 24px;
      align-items: stretch;
    }}
    .panel {{
      position: relative;
      overflow: hidden;
      background: var(--paper);
      border: 1px solid rgba(255, 255, 255, 0.45);
      border-radius: var(--radius-xl);
      box-shadow: var(--shadow);
      backdrop-filter: blur(16px);
    }}
    .hero {{
      padding: 34px;
      min-height: 100%;
      background:
        linear-gradient(160deg, rgba(255, 255, 255, 0.74), rgba(255, 248, 239, 0.82)),
        linear-gradient(140deg, rgba(217, 93, 57, 0.08), rgba(18, 116, 117, 0.08));
    }}
    .hero::after {{
      content: "";
      position: absolute;
      right: -70px;
      bottom: -80px;
      width: 240px;
      height: 240px;
      background: radial-gradient(circle, rgba(217, 93, 57, 0.16), transparent 68%);
      pointer-events: none;
    }}
    .eyebrow {{
      display: inline-flex;
      align-items: center;
      gap: 10px;
      padding: 8px 14px;
      border-radius: 999px;
      background: rgba(18, 116, 117, 0.1);
      color: #115e59;
      font-size: 13px;
      font-weight: 700;
      letter-spacing: 0.08em;
      text-transform: uppercase;
    }}
    h1 {{
      margin: 18px 0 12px;
      font-size: clamp(2.4rem, 5vw, 4.7rem);
      line-height: 0.96;
      letter-spacing: -0.05em;
      max-width: 9ch;
    }}
    p {{
      color: var(--muted);
      line-height: 1.6;
      margin: 0;
    }}
    .lead {{
      max-width: 54ch;
      font-size: 1.04rem;
      margin-bottom: 22px;
    }}
    .stat-grid {{
      display: grid;
      grid-template-columns: repeat(3, minmax(0, 1fr));
      gap: 14px;
      margin: 28px 0 22px;
    }}
    .stat {{
      padding: 18px;
      border-radius: var(--radius-lg);
      background: rgba(255, 255, 255, 0.62);
      border: 1px solid rgba(148, 163, 184, 0.16);
    }}
    .stat strong {{
      display: block;
      font-size: 1.35rem;
      margin-bottom: 6px;
      color: #111827;
    }}
    .stat span {{
      font-size: 0.93rem;
      color: var(--muted);
    }}
    .badges {{
      display: flex;
      flex-wrap: wrap;
      gap: 10px;
      margin-top: 18px;
    }}
    .badge {{
      display: inline-flex;
      align-items: center;
      gap: 8px;
      padding: 10px 14px;
      border-radius: 999px;
      background: rgba(255, 255, 255, 0.76);
      border: 1px solid rgba(148, 163, 184, 0.2);
      color: #334155;
      font-size: 0.92rem;
      font-weight: 600;
    }}
    .form-panel {{
      padding: 24px;
      background:
        linear-gradient(180deg, rgba(255, 255, 255, 0.72), rgba(250, 245, 237, 0.86));
    }}
    .form-card {{
      padding: 22px;
      border-radius: 24px;
      background: var(--paper-strong);
      border: 1px solid rgba(148, 163, 184, 0.16);
    }}
    .section-title {{
      margin: 0 0 6px;
      font-size: 1.35rem;
      line-height: 1.1;
    }}
    .section-copy {{
      margin-bottom: 16px;
      color: var(--muted);
      font-size: 0.96rem;
    }}
    label {{
      display: block;
      margin: 0 0 8px;
      font-weight: 700;
      font-size: 0.95rem;
      color: #334155;
    }}
    input, select {{
      width: 100%;
      padding: 13px 14px;
      border-radius: var(--radius-sm);
      border: 1px solid rgba(100, 116, 139, 0.28);
      background: rgba(255, 255, 255, 0.9);
      color: #0f172a;
      transition: border-color 140ms ease, box-shadow 140ms ease, transform 140ms ease;
    }}
    input:focus, select:focus {{
      outline: none;
      border-color: rgba(217, 93, 57, 0.7);
      box-shadow: 0 0 0 4px rgba(217, 93, 57, 0.12);
    }}
    input[type="file"] {{
      padding: 12px;
      background:
        linear-gradient(180deg, rgba(255, 255, 255, 0.98), rgba(249, 250, 251, 0.92));
    }}
    input[type="file"]::file-selector-button {{
      margin-right: 12px;
      border: 0;
      border-radius: 10px;
      padding: 10px 14px;
      font-weight: 700;
      background: #efe7db;
      color: #8a3d20;
      cursor: pointer;
    }}
    button {{
      margin-top: 8px;
      width: 100%;
      border: 0;
      border-radius: 18px;
      padding: 16px 18px;
      font-weight: 700;
      font-size: 1rem;
      cursor: pointer;
      background: linear-gradient(135deg, var(--accent) 0%, var(--accent-2) 100%);
      color: white;
      box-shadow: 0 18px 35px rgba(217, 93, 57, 0.26);
      transition: transform 150ms ease, box-shadow 150ms ease, filter 150ms ease;
    }}
    button:hover {{
      transform: translateY(-1px);
      box-shadow: 0 22px 42px rgba(217, 93, 57, 0.3);
      filter: saturate(1.02);
    }}
    .row {{
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 16px;
    }}
    .small {{
      font-size: 14px;
      color: var(--muted);
    }}
    .field {{
      margin-bottom: 16px;
    }}
    .mode-pills {{
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 10px;
      margin-bottom: 16px;
    }}
    .pill {{
      position: relative;
      padding: 14px 14px 14px 42px;
      border-radius: 16px;
      border: 1px solid rgba(100, 116, 139, 0.18);
      background: rgba(255, 255, 255, 0.72);
      color: #334155;
      font-weight: 700;
      cursor: pointer;
      user-select: none;
    }}
    .pill input {{
      position: absolute;
      opacity: 0;
      pointer-events: none;
    }}
    .pill::before {{
      content: "";
      position: absolute;
      left: 14px;
      top: 50%;
      width: 16px;
      height: 16px;
      border-radius: 999px;
      border: 2px solid rgba(100, 116, 139, 0.46);
      transform: translateY(-50%);
      background: white;
    }}
    .pill.active {{
      border-color: rgba(18, 116, 117, 0.32);
      background: linear-gradient(135deg, rgba(18, 116, 117, 0.12), rgba(217, 93, 57, 0.1));
      color: #0f172a;
    }}
    .pill.active::before {{
      border-color: var(--accent-3);
      box-shadow: inset 0 0 0 4px var(--accent-3);
    }}
    .helper-grid {{
      display: grid;
      grid-template-columns: repeat(3, minmax(0, 1fr));
      gap: 10px;
      margin-top: 16px;
    }}
    .helper {{
      padding: 12px;
      border-radius: 14px;
      background: rgba(255, 255, 255, 0.7);
      border: 1px solid rgba(148, 163, 184, 0.14);
      font-size: 0.88rem;
      color: #475569;
    }}
    .footer-note {{
      margin-top: 16px;
      font-size: 0.85rem;
      color: #64748b;
    }}
    .loading {{
      display: none;
      margin-top: 14px;
      padding: 14px 16px;
      border-radius: 16px;
      background: rgba(18, 116, 117, 0.08);
      color: #115e59;
      border: 1px solid rgba(18, 116, 117, 0.18);
      font-weight: 600;
    }}
    .loading.show {{
      display: block;
    }}
    .progress-shell {{
      display: none;
      margin-top: 14px;
      padding: 16px;
      border-radius: 18px;
      background: rgba(15, 23, 42, 0.05);
      border: 1px solid rgba(100, 116, 139, 0.16);
    }}
    .progress-shell.show {{
      display: block;
    }}
    .progress-meta {{
      display: flex;
      justify-content: space-between;
      gap: 12px;
      align-items: center;
      margin-bottom: 10px;
      font-weight: 700;
      color: #1f2937;
    }}
    .progress-track {{
      width: 100%;
      height: 12px;
      border-radius: 999px;
      overflow: hidden;
      background: rgba(148, 163, 184, 0.25);
    }}
    .progress-fill {{
      width: 0%;
      height: 100%;
      border-radius: inherit;
      background: linear-gradient(90deg, var(--accent-3), var(--accent), var(--accent-2));
      transition: width 220ms ease;
    }}
    .progress-status {{
      margin-top: 10px;
      color: #475569;
      font-size: 0.95rem;
      min-height: 1.4em;
    }}
    .progress-summary {{
      margin-top: 8px;
      color: #334155;
      font-size: 0.92rem;
      line-height: 1.5;
      min-height: 1.5em;
    }}
    .download-link {{
      display: none;
      margin-top: 14px;
      text-align: center;
      text-decoration: none;
      border-radius: 16px;
      padding: 14px 16px;
      font-weight: 700;
      background: linear-gradient(135deg, #127475 0%, #0f766e 100%);
      color: white;
      box-shadow: 0 14px 30px rgba(18, 116, 117, 0.22);
    }}
    .download-link.show {{
      display: block;
    }}
    .dot {{
      display: inline-block;
      width: 8px;
      height: 8px;
      margin-right: 8px;
      border-radius: 999px;
      background: var(--accent-3);
      box-shadow: 14px 0 0 rgba(18, 116, 117, 0.45), 28px 0 0 rgba(18, 116, 117, 0.22);
      animation: pulse 1s infinite linear;
    }}
    @keyframes pulse {{
      0% {{ transform: translateX(0); opacity: 1; }}
      50% {{ transform: translateX(4px); opacity: 0.72; }}
      100% {{ transform: translateX(0); opacity: 1; }}
    }}
    @media (max-width: 720px) {{
      .shell {{
        grid-template-columns: 1fr;
      }}
      .row {{
        grid-template-columns: 1fr;
      }}
      .mode-pills {{
        grid-template-columns: 1fr;
      }}
      .helper-grid {{
        grid-template-columns: 1fr;
      }}
      .stat-grid {{
        grid-template-columns: 1fr;
      }}
      .wrap {{
        padding: 16px 14px 28px;
      }}
      .hero, .form-panel {{
        padding: 20px;
      }}
      .form-card {{
        padding: 20px;
      }}
    }}
  </style>
</head>
<body>
  <div class="wrap">
    <div class="shell">
      <section class="panel hero">
        <div class="eyebrow">Vercel Edition</div>
        <h1>Compress large decks without wrecking the slides.</h1>
        <p class="lead">Drop in a PowerPoint, pick a target, and let the app squeeze oversized images and supported embedded videos into a smaller, easier-to-share deck.</p>
        <div class="stat-grid">
          <div class="stat">
            <strong>Images</strong>
            <span>JPG and PNG assets are recompressed inside the PPT package.</span>
          </div>
          <div class="stat">
            <strong>Video-Aware</strong>
            <span>MP4, MOV, and M4V media can be reduced when the runtime supports ffmpeg.</span>
          </div>
          <div class="stat">
            <strong>Same Layout</strong>
            <span>Slides, structure, and content placement stay intact.</span>
          </div>
        </div>
        <div class="badges">
          <div class="badge">Target-size mode for quick sharing</div>
          <div class="badge">Quality mode for tighter control</div>
          <div class="badge">{video_note}</div>
        </div>
        {notice}
      </section>

      <section class="panel form-panel">
        <div class="form-card">
          <h2 class="section-title">Upload and reduce</h2>
          <p class="section-copy">Built for deployment on Vercel with a clean upload flow, faster PPT compression, and a broader file conversion toolbox.</p>
          <form id="compress-form" method="post" action="/process" enctype="multipart/form-data">
            <div class="field">
              <label for="source_file">Source file</label>
              <input id="source_file" name="source_file" type="file" accept=".ppt,.pptx,.pdf,.wav,.mp3,.m4a,.aac,.ogg,.flac,.wma,.mp4,.mov,.m4v,.avi,.mkv,.webm,.wmv,.mpeg,.mpg" required>
            </div>

            <div class="field">
              <label>Workflow</label>
              <div class="mode-pills">
                <label class="pill active" data-mode-choice="reduce">
                  <input type="radio" name="workflow" value="reduce" checked>
                  Reduce PPT size
                </label>
                <label class="pill" data-mode-choice="convert">
                  <input type="radio" name="workflow" value="convert">
                  Convert file
                </label>
              </div>
            </div>

            <div class="field" data-workflow-field="reduce">
              <label>PPT compression mode</label>
              <div class="mode-pills">
                <label class="pill active" data-reduce-choice="target_mb">
                  <input type="radio" name="mode" value="target_mb" checked>
                  Hit a target size
                </label>
                <label class="pill" data-reduce-choice="quality">
                  <input type="radio" name="mode" value="quality">
                  Tune by quality
                </label>
              </div>
            </div>

            <div class="row" data-workflow-field="reduce">
              <div class="field" data-reduce-field="target_mb">
                <label for="target_mb">Target size (MB)</label>
                <input id="target_mb" name="target_mb" type="number" min="0.1" step="0.1" value="8.0">
              </div>
              <div class="field" data-reduce-field="quality">
                <label for="quality">Quality</label>
                <select id="quality" name="quality">
                  <option value="medium">Medium</option>
                  <option value="low">Low</option>
                  <option value="high">High</option>
                  <option value="60">Custom 60</option>
                </select>
              </div>
            </div>

            <div class="row" data-workflow-field="reduce">
              <div class="field">
                <label for="scale">Scale</label>
                <input id="scale" name="scale" type="number" min="0.1" max="1.0" step="0.01" value="0.85">
              </div>
              <div class="field">
                <label for="preset_hint">Recommended use</label>
                <select id="preset_hint" disabled>
                  <option>8 MB for email/share links</option>
                </select>
              </div>
            </div>

            <div class="field" data-workflow-field="convert" style="display:none;">
              <label for="conversion_preset">Convert file to</label>
              <select id="conversion_preset" name="conversion_preset">
                {preset_options_markup()}
              </select>
              <p class="footer-note">{office_note}</p>
            </div>

            <button id="submit-button" type="submit">Compress PPT</button>
            <div id="loading-state" class="loading">
              <span class="dot"></span>
              Processing is running. Live progress is shown below.
            </div>
            <div id="progress-shell" class="progress-shell" aria-live="polite">
              <div class="progress-meta">
                <span id="progress-label">Waiting to start</span>
                <span id="progress-percent">0%</span>
              </div>
              <div class="progress-track">
                <div id="progress-fill" class="progress-fill"></div>
              </div>
              <div id="progress-status" class="progress-status">Your file will start processing as soon as upload completes.</div>
              <div id="progress-summary" class="progress-summary"></div>
              <a id="download-link" class="download-link" href="">Download result</a>
            </div>

            <div class="helper-grid">
              <div class="helper">Reduce PPT size for oversized screenshots, exported dashboards, and decks with embedded media.</div>
              <div class="helper">Convert WAV to MP3, MP3 to WAV, or common video formats to MP4 with ffmpeg-backed processing.</div>
              <div class="helper">PPT to PDF and PDF to PPTX show up only when the runtime has an Office conversion engine.</div>
            </div>
            <p class="footer-note">This deployed UI uses FastAPI rather than Streamlit so it fits Vercel's Python runtime model cleanly.</p>
          </form>
        </div>
      </section>
    </div>
  </div>
  <script>
    const pills = Array.from(document.querySelectorAll('[data-mode-choice]'));
    const workflowInputs = Array.from(document.querySelectorAll('input[name="workflow"]'));
    const reducePills = Array.from(document.querySelectorAll('[data-reduce-choice]'));
    const modeInputs = Array.from(document.querySelectorAll('input[name="mode"]'));
    const workflowFields = Array.from(document.querySelectorAll('[data-workflow-field]'));
    const targetField = document.querySelector('[data-reduce-field="target_mb"]');
    const qualityField = document.querySelector('[data-reduce-field="quality"]');
    const form = document.getElementById('compress-form');
    const loadingState = document.getElementById('loading-state');
    const submitButton = document.getElementById('submit-button');
    const progressShell = document.getElementById('progress-shell');
    const progressFill = document.getElementById('progress-fill');
    const progressPercent = document.getElementById('progress-percent');
    const progressLabel = document.getElementById('progress-label');
    const progressStatus = document.getElementById('progress-status');
    const progressSummary = document.getElementById('progress-summary');
    const downloadLink = document.getElementById('download-link');

    function setBusyState(active) {{
      submitButton.disabled = active;
      loadingState.classList.toggle('show', active);
      progressShell.classList.toggle('show', active);
      if (!active) {{
        submitButton.textContent = document.querySelector('input[name="workflow"]:checked')?.value === 'convert'
          ? 'Convert File'
          : 'Compress PPT';
      }}
    }}

    function updateProgress(job) {{
      const percent = Number(job.progress || 0);
      progressFill.style.width = `${{percent}}%`;
      progressPercent.textContent = `${{percent}}%`;
      progressLabel.textContent = job.state === 'complete'
        ? 'Completed'
        : job.state === 'failed'
          ? 'Failed'
          : 'Processing';
      progressStatus.textContent = job.error || job.message || 'Processing your file...';
      progressSummary.textContent = job.summary || '';

      if (job.download_ready && job.download_url) {{
        downloadLink.href = job.download_url;
        downloadLink.download = job.output_name || '';
        downloadLink.classList.add('show');
      }} else {{
        downloadLink.classList.remove('show');
      }}
    }}

    async function pollJob(jobId) {{
      while (true) {{
        const response = await fetch(`/api/jobs/${{jobId}}`, {{ cache: 'no-store' }});
        if (!response.ok) {{
          throw new Error('Could not fetch live job status.');
        }}
        const job = await response.json();
        updateProgress(job);

        if (job.state === 'complete') {{
          setBusyState(false);
          return;
        }}
        if (job.state === 'failed') {{
          setBusyState(false);
          return;
        }}

        await new Promise((resolve) => window.setTimeout(resolve, 900));
      }}
    }}

    function syncWorkflowUI() {{
      const activeWorkflow = workflowInputs.find((input) => input.checked)?.value || 'reduce';
      pills.forEach((pill) => {{
        pill.classList.toggle('active', pill.dataset.modeChoice === activeWorkflow);
      }});
      workflowFields.forEach((field) => {{
        const matches = field.dataset.workflowField === activeWorkflow;
        field.style.display = matches ? '' : 'none';
      }});
      submitButton.textContent = activeWorkflow === 'convert' ? 'Convert File' : 'Compress PPT';
    }}

    function syncModeUI() {{
      const activeMode = modeInputs.find((input) => input.checked)?.value || 'target_mb';
      reducePills.forEach((pill) => {{
        pill.classList.toggle('active', pill.dataset.reduceChoice === activeMode);
      }});
      targetField.style.opacity = activeMode === 'target_mb' ? '1' : '0.68';
      qualityField.style.opacity = activeMode === 'quality' ? '1' : '0.68';
    }}

    workflowInputs.forEach((input) => {{
      input.addEventListener('change', syncWorkflowUI);
    }});
    modeInputs.forEach((input) => {{
      input.addEventListener('change', syncModeUI);
    }});

    form.addEventListener('submit', async (event) => {{
      event.preventDefault();
      submitButton.textContent = 'Starting...';
      progressFill.style.width = '0%';
      progressPercent.textContent = '0%';
      progressLabel.textContent = 'Uploading';
      progressStatus.textContent = 'Sending your file to the server.';
      progressSummary.textContent = '';
      downloadLink.classList.remove('show');
      downloadLink.removeAttribute('href');
      setBusyState(true);

      try {{
        const response = await fetch('/api/jobs', {{
          method: 'POST',
          body: new FormData(form),
        }});
        if (!response.ok) {{
          const errorData = await response.json().catch(() => ({{ error: 'Processing could not be started.' }}));
          throw new Error(errorData.error || 'Processing could not be started.');
        }}

        const data = await response.json();
        updateProgress(data);
        submitButton.textContent = 'Working...';
        await pollJob(data.id);
      }} catch (error) {{
        updateProgress({{
          state: 'failed',
          progress: 100,
          message: 'Processing failed.',
          error: error.message || 'Processing failed.',
          summary: '',
          download_ready: false,
        }});
        setBusyState(false);
      }}
    }});

    syncWorkflowUI();
    syncModeUI();
  </script>
</body>
</html>
"""


@app.get("/", response_class=HTMLResponse)
async def home() -> HTMLResponse:
    return HTMLResponse(render_page())


@app.get("/health")
async def health() -> JSONResponse:
    return JSONResponse({"ok": True, **capability_summary()})


@app.post("/api/jobs")
async def create_processing_job(
    source_file: UploadFile = File(...),
    workflow: str = Form("reduce"),
    mode: str = Form("target_mb"),
    target_mb: float = Form(8.0),
    quality: str = Form("medium"),
    scale: float = Form(0.85),
    conversion_preset: str = Form("audio_to_mp3"),
) -> JSONResponse:
    if not source_file.filename:
        return JSONResponse({"error": "Please upload a valid file."}, status_code=400)

    file_bytes = await source_file.read()
    job_id = create_job(source_file.filename, workflow)

    worker = threading.Thread(
        target=run_job,
        kwargs={
            "job_id": job_id,
            "filename": source_file.filename,
            "file_bytes": file_bytes,
            "workflow": workflow,
            "mode": mode,
            "target_mb": target_mb,
            "quality": quality,
            "scale": scale,
            "conversion_preset": conversion_preset,
        },
        daemon=True,
    )
    worker.start()

    payload = serialize_job(job_id)
    return JSONResponse(payload or {"error": "Could not create job."}, status_code=200 if payload else 500)


@app.get("/api/jobs/{job_id}")
async def get_processing_job(job_id: str) -> JSONResponse:
    payload = serialize_job(job_id)
    if payload is None:
        return JSONResponse({"error": "Job not found."}, status_code=404)
    return JSONResponse(payload)


@app.get("/api/jobs/{job_id}/download")
async def download_processing_job(job_id: str) -> Response:
    payload = serialize_job(job_id)
    if payload is None:
        return JSONResponse({"error": "Job not found."}, status_code=404)
    if not payload["download_ready"] or not payload["output_path"]:
        return JSONResponse({"error": "Job is not ready for download yet."}, status_code=409)

    with open(payload["output_path"], "rb") as f:
        output_bytes = f.read()

    headers = {
        "Content-Disposition": f'attachment; filename="{payload["output_name"]}"',
        "X-Compression-Status": payload["summary"],
    }
    return Response(
        content=output_bytes,
        media_type=payload["media_type"] or "application/octet-stream",
        headers=headers,
    )


@app.post("/process")
async def process_file(
    source_file: UploadFile = File(...),
    workflow: str = Form("reduce"),
    mode: str = Form("target_mb"),
    target_mb: float = Form(8.0),
    quality: str = Form("medium"),
    scale: float = Form(0.85),
    conversion_preset: str = Form("audio_to_mp3"),
) -> Response:
    if not source_file.filename:
        return HTMLResponse(render_page("Please upload a valid file.", "error"), status_code=400)

    file_bytes = await source_file.read()

    with tempfile.TemporaryDirectory(prefix="ppt_api_") as tmpdir:
        input_path = os.path.join(tmpdir, source_file.filename)

        with open(input_path, "wb") as f:
            f.write(file_bytes)

        if workflow == "convert":
            try:
                output_path, media_type = convert_file(input_path, conversion_preset, tmpdir)
            except Exception as exc:
                return HTMLResponse(render_page(str(exc), "error"), status_code=400)

            output_name = os.path.basename(output_path)
            status_text = f"Converted {source_file.filename} to {output_name}."
        else:
            if not source_file.filename.lower().endswith(".pptx"):
                return HTMLResponse(render_page("PPT reduction requires a .pptx file.", "error"), status_code=400)

            output_name = f"{Path(source_file.filename).stem}_compressed.pptx"
            output_path = os.path.join(tmpdir, output_name)
            media_type = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
            original_mb = file_size_mb(input_path)
            media_stats = analyze_ppt_media(input_path)

            if mode == "quality":
                quality_value = parse_quality_value(quality)
                rewrite_pptx_once(
                    input_path=input_path,
                    output_path=output_path,
                    quality=quality_value,
                    scale=scale,
                )
                status_text = (
                    f"Original: {original_mb:.2f} MB. "
                    f"Mode: quality {quality_value}, scale {scale:.2f}. "
                    f"Supported assets: {media_stats.image_files} image(s), {media_stats.video_files} video(s)."
                )
            else:
                used_quality, final_mb, _, found_under_target = reduce_by_target_mb(
                    input_path=input_path,
                    output_path=output_path,
                    target_mb=target_mb,
                )
                if found_under_target:
                    status_text = (
                        f"Original: {original_mb:.2f} MB. "
                        f"Output: {final_mb:.2f} MB for target {target_mb:.2f} MB. "
                        f"Selected quality approx: {used_quality}. "
                        f"Supported assets: {media_stats.image_files} image(s), {media_stats.video_files} video(s)."
                    )
                else:
                    status_text = (
                        f"Original: {original_mb:.2f} MB. "
                        f"Could not reach {target_mb:.2f} MB. "
                        f"Supported image/video bytes: {bytes_to_mb(media_stats.compressible_bytes):.2f} MB."
                    )

        with open(output_path, "rb") as f:
            output_bytes = f.read()

    headers = {
        "Content-Disposition": f'attachment; filename="{output_name}"',
        "X-Compression-Status": status_text,
    }
    return Response(
        content=output_bytes,
        media_type=media_type,
        headers=headers,
    )


@app.post("/compress")
async def compress_alias(
    source_file: UploadFile = File(...),
    workflow: str = Form("reduce"),
    mode: str = Form("target_mb"),
    target_mb: float = Form(8.0),
    quality: str = Form("medium"),
    scale: float = Form(0.85),
    conversion_preset: str = Form("audio_to_mp3"),
) -> Response:
    return await process_file(
        source_file=source_file,
        workflow=workflow,
        mode=mode,
        target_mb=target_mb,
        quality=quality,
        scale=scale,
        conversion_preset=conversion_preset,
    )
