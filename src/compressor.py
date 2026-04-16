"""Compression engine for images, PDFs, and videos."""

import os
import shutil
import subprocess
from pathlib import Path

from rich.console import Console

console = Console()

# Minimum savings ratio to keep a compressed file (10%)
MIN_SAVINGS_RATIO = 0.10

# Image settings
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tiff", ".tif"}
JPEG_QUALITY = 75
MAX_IMAGE_DIMENSION = 4000

# PDF extensions
PDF_EXTENSIONS = {".pdf"}

# Video settings
VIDEO_EXTENSIONS = {".mp4", ".avi", ".mov", ".mkv", ".wmv", ".flv", ".webm", ".m4v"}
VIDEO_CRF = 28
VIDEO_MAX_HEIGHT = 1080


def compress_image(filepath: Path) -> tuple[Path, int, int] | None:
    """Compress an image file using Pillow.

    Returns (compressed_path, original_size, new_size) or None if not worth it.
    """
    from PIL import Image

    original_size = filepath.stat().st_size
    output_path = filepath.with_stem(filepath.stem + "_compressed")

    try:
        with Image.open(filepath) as img:
            # Resize if any dimension exceeds the max
            w, h = img.size
            if w > MAX_IMAGE_DIMENSION or h > MAX_IMAGE_DIMENSION:
                ratio = min(MAX_IMAGE_DIMENSION / w, MAX_IMAGE_DIMENSION / h)
                new_size = (int(w * ratio), int(h * ratio))
                img = img.resize(new_size, Image.LANCZOS)

            # Convert RGBA to RGB for JPEG output
            ext = filepath.suffix.lower()
            if ext in {".jpg", ".jpeg"} and img.mode == "RGBA":
                img = img.convert("RGB")

            if ext in {".jpg", ".jpeg"}:
                img.save(output_path, "JPEG", quality=JPEG_QUALITY, optimize=True)
            elif ext == ".png":
                img.save(output_path, "PNG", optimize=True)
            elif ext == ".webp":
                img.save(output_path, "WEBP", quality=JPEG_QUALITY)
            else:
                # Convert other formats to JPEG
                if img.mode == "RGBA":
                    img = img.convert("RGB")
                output_path = output_path.with_suffix(".jpg")
                img.save(output_path, "JPEG", quality=JPEG_QUALITY, optimize=True)

        new_size = output_path.stat().st_size
        savings = (original_size - new_size) / original_size

        if savings < MIN_SAVINGS_RATIO:
            output_path.unlink()
            return None

        return output_path, original_size, new_size

    except Exception as e:
        console.print(f"[red]Image compression failed: {e}[/red]")
        if output_path.exists():
            output_path.unlink()
        return None


def compress_pdf(filepath: Path) -> tuple[Path, int, int] | None:
    """Compress a PDF file using pikepdf.

    Returns (compressed_path, original_size, new_size) or None if not worth it.
    """
    import pikepdf

    original_size = filepath.stat().st_size
    output_path = filepath.with_stem(filepath.stem + "_compressed")

    try:
        with pikepdf.open(filepath) as pdf:
            pdf.save(
                output_path,
                compress_streams=True,
                object_stream_mode=pikepdf.ObjectStreamMode.generate,
                recompress_flate=True,
            )

        new_size = output_path.stat().st_size
        savings = (original_size - new_size) / original_size

        if savings < MIN_SAVINGS_RATIO:
            output_path.unlink()
            return None

        return output_path, original_size, new_size

    except Exception as e:
        console.print(f"[red]PDF compression failed: {e}[/red]")
        if output_path.exists():
            output_path.unlink()
        return None


def _detect_hw_encoder() -> tuple[str, list[str]] | None:
    """Detect available hardware encoder (NVENC, QSV, AMF).

    Returns (encoder_name, extra_args) or None if no HW encoder is available.
    """
    # Try each HW encoder with a quick test
    hw_encoders = [
        ("h264_nvenc", ["-preset", "p4", "-cq", str(VIDEO_CRF)]),   # NVIDIA
        ("h264_qsv", ["-preset", "faster", "-global_quality", str(VIDEO_CRF)]),  # Intel
        ("h264_amf", ["-quality", "speed", "-qp_i", str(VIDEO_CRF), "-qp_p", str(VIDEO_CRF)]),  # AMD
    ]

    for encoder, args in hw_encoders:
        try:
            result = subprocess.run(
                ["ffmpeg", "-f", "lavfi", "-i", "nullsrc=s=16x16:d=0.1",
                 "-c:v", encoder, "-f", "null", "-"],
                capture_output=True, timeout=10,
            )
            if result.returncode == 0:
                return encoder, args
        except Exception:
            continue

    return None


def compress_video(filepath: Path) -> tuple[Path, int, int] | None:
    """Compress a video file using ffmpeg with hardware acceleration if available.

    Returns (compressed_path, original_size, new_size) or None if not worth it.
    """
    if not shutil.which("ffmpeg"):
        console.print("[yellow]ffmpeg not found — skipping video compression.[/yellow]")
        console.print("[yellow]Install with: winget install ffmpeg[/yellow]")
        return None

    original_size = filepath.stat().st_size
    output_path = filepath.with_stem(filepath.stem + "_compressed")
    # Always output as mp4
    output_path = output_path.with_suffix(".mp4")

    # Detect hardware encoder
    hw = _detect_hw_encoder()
    if hw:
        encoder, encoder_args = hw
        console.print(f"  [dim]Using hardware encoder: {encoder}[/dim]")
        video_args = ["-c:v", encoder] + encoder_args
    else:
        console.print("  [dim]Using software encoder (libx264 superfast)[/dim]")
        video_args = [
            "-c:v", "libx264",
            "-crf", str(VIDEO_CRF),
            "-preset", "superfast",
        ]

    try:
        cmd = [
            "ffmpeg", "-i", str(filepath),
            *video_args,
            "-c:a", "aac", "-b:a", "128k",
            "-vf", f"scale=-2:'min({VIDEO_MAX_HEIGHT},ih)'",
            "-movflags", "+faststart",
            "-y",  # overwrite output
            str(output_path),
        ]

        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=7200,  # 2 hour timeout
        )

        if result.returncode != 0:
            console.print(f"[red]ffmpeg error: {result.stderr[:500]}[/red]")
            if output_path.exists():
                output_path.unlink()
            return None

        new_size = output_path.stat().st_size
        savings = (original_size - new_size) / original_size

        if savings < MIN_SAVINGS_RATIO:
            output_path.unlink()
            return None

        return output_path, original_size, new_size

    except subprocess.TimeoutExpired:
        console.print("[red]Video compression timed out (>2 hours).[/red]")
        if output_path.exists():
            output_path.unlink()
        return None
    except Exception as e:
        console.print(f"[red]Video compression failed: {e}[/red]")
        if output_path.exists():
            output_path.unlink()
        return None


def compress_file(filepath: Path) -> tuple[Path, int, int] | None:
    """Compress a file based on its extension.

    Returns (compressed_path, original_size, new_size) or None if skipped/failed.
    """
    ext = filepath.suffix.lower()

    if ext in IMAGE_EXTENSIONS:
        return compress_image(filepath)
    elif ext in PDF_EXTENSIONS:
        return compress_pdf(filepath)
    elif ext in VIDEO_EXTENSIONS:
        return compress_video(filepath)
    else:
        return None


def is_compressible(mime_type: str, filename: str) -> bool:
    """Check if a file type is supported for compression."""
    ext = Path(filename).suffix.lower()
    return ext in IMAGE_EXTENSIONS | PDF_EXTENSIONS | VIDEO_EXTENSIONS
