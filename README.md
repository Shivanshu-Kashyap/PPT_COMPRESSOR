# PPT & Media Toolkit

Reduce `.pptx` file size and convert common office, audio, and video formats.

## Features

- Reduce by **quality** (`low`, `medium`, `high`, or numeric `1-95`)
- Reduce by **target size in MB** (`--target-mb`)
- Keeps slides/layout intact and optimizes supported media under `ppt/media`
- Recompresses embedded JPG/PNG images and MP4/M4V/MOV videos when possible
- Convert **audio to MP3/WAV**
- Convert **video to MP4**
- Convert **PPT to PDF** and **PDF to PPTX** when the runtime has LibreOffice available

## Setup

```powershell
cd c:\Development\PPT_Size_Reducer
python -m pip install -r requirements.txt
```

## Web UI (Direct Upload)

Run:

```powershell
streamlit run app.py
```

Then in the browser:

- Choose **Reduce PPT** or **Convert file**
- Upload your source file
- Pick the output mode you want
- Download the result

## Vercel Deployment

This repo now includes a Vercel-compatible FastAPI entrypoint in `server.py`.

- Local Streamlit UI: `streamlit run app.py`
- Vercel deployment entrypoint: `server.py`

Notes:

- Vercel's Python runtime expects an exported ASGI/WSGI app, which is why the Streamlit file alone was not enough.
- Vercel can detect `server.py` automatically, so no custom `vercel.json` runtime config is required for this setup.
- Video and audio conversion depend on `ffmpeg` being available in the runtime.
- PPT/PDF conversion depends on LibreOffice being available in the runtime.
- When runtime tools are missing, unsupported conversion options are disabled in the UI.

## Usage

### 1) Reduce by quality

```powershell
python reduce_ppt_size.py input.pptx -o output.pptx --quality medium
```

Or numeric quality:

```powershell
python reduce_ppt_size.py input.pptx -o output.pptx --quality 55
```

Optional manual scale (0.1 to 1.0):

```powershell
python reduce_ppt_size.py input.pptx -o output.pptx --quality 60 --scale 0.85
```

### 2) Reduce by target MB

```powershell
python reduce_ppt_size.py input.pptx -o output.pptx --target-mb 8
```

The script tries multiple quality/scale combinations until it reaches the target, or saves the best possible result.

If the presentation contains already-compressed media, unsupported video formats, or non-media-heavy content, exact target MB may not be achievable. In that case, the tool saves the best possible compressed output and shows a warning.

## Notes

- Works on `.pptx` (zip-based) files.
- Very large PNG/JPG images and embedded MP4/MOV/M4V files usually provide the biggest reduction.
- Some files may not hit exact MB target if quality reaches practical limits.
- Audio/video conversion is powered by `ffmpeg`.
- PPT/PDF conversion is best-effort and depends on an Office conversion engine such as LibreOffice.
