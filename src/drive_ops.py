"""Google Drive file operations: download, upload, trash."""

import io
import zipfile
from pathlib import Path

from googleapiclient.http import MediaFileUpload, MediaIoBaseDownload
from rich.progress import (
    BarColumn,
    DownloadColumn,
    Progress,
    SpinnerColumn,
    TextColumn,
    TransferSpeedColumn,
)

from .scanner import format_size

TMP_DIR = Path(__file__).resolve().parent.parent / "tmp"


def ensure_tmp_dir():
    """Create the tmp directory if it doesn't exist."""
    TMP_DIR.mkdir(exist_ok=True)


def download_file(
    service, file_id: str, filename: str, unique: bool = False, quiet: bool = False
) -> Path:
    """Download a file from Google Drive to the local tmp directory.

    Args:
        quiet: If True, skip the progress bar (for parallel execution).
    """
    ensure_tmp_dir()
    if unique:
        # Use file_id prefix to avoid collisions in parallel downloads
        dest_path = TMP_DIR / f"{file_id[:8]}_{filename}"
    else:
        dest_path = TMP_DIR / filename

    request = service.files().get_media(fileId=file_id)
    fh = io.FileIO(str(dest_path), "wb")
    downloader = MediaIoBaseDownload(fh, request)

    if quiet:
        done = False
        while not done:
            status, done = downloader.next_chunk()
    else:
        with Progress(
            TextColumn("[bold blue]Downloading"),
            BarColumn(),
            DownloadColumn(),
            TransferSpeedColumn(),
        ) as progress:
            task = progress.add_task("download", total=None)
            done = False
            while not done:
                status, done = downloader.next_chunk()
                if status:
                    progress.update(task, completed=int(status.resumable_progress or 0))

    fh.close()
    return dest_path


def upload_replacement(
    service, file_id: str, filepath: Path, mime_type: str = None, quiet: bool = False
):
    """Upload a compressed file as a replacement for the original on Drive.

    This updates the file content in-place, preserving its ID, sharing settings, and links.

    Args:
        quiet: If True, skip the progress bar (for parallel execution).
    """
    media = MediaFileUpload(str(filepath), resumable=True)

    if quiet:
        request = service.files().update(fileId=file_id, media_body=media)
        response = None
        while response is None:
            status, response = request.next_chunk()
    else:
        with Progress(
            TextColumn("[bold green]Uploading"),
            BarColumn(),
            DownloadColumn(),
            TransferSpeedColumn(),
        ) as progress:
            task = progress.add_task("upload", total=filepath.stat().st_size)

            request = service.files().update(fileId=file_id, media_body=media)
            response = None
            while response is None:
                status, response = request.next_chunk()
                if status:
                    progress.update(task, completed=int(status.resumable_progress or 0))

    return response


def trash_file(service, file_id: str):
    """Move a file to Google Drive trash (recoverable for 30 days)."""
    service.files().update(
        fileId=file_id,
        body={"trashed": True},
    ).execute()


def get_folder_path(service, file: dict, cache: dict = None) -> str:
    """Resolve the full folder path for a file by walking up the parent chain.

    Uses a cache dict to avoid redundant API calls across multiple files.
    """
    if cache is None:
        cache = {}

    parents = file.get("parents", [])
    if not parents:
        return "My Drive"

    parent_id = parents[0]
    parts = []

    while parent_id:
        if parent_id in cache:
            parts.append(cache[parent_id])
            parent_id = None
        else:
            try:
                parent = (
                    service.files()
                    .get(fileId=parent_id, fields="id, name, parents")
                    .execute()
                )
                name = parent.get("name", "Unknown")
                cache[parent_id] = name
                parts.append(name)
                parent_parents = parent.get("parents", [])
                parent_id = parent_parents[0] if parent_parents else None
            except Exception:
                parts.append("...")
                break

    parts.reverse()
    return "/".join(parts)


def download_folder_as_zip(
    service, folder_name: str, files: list[dict], dest_dir: Path = None
) -> Path:
    """Download all files in a folder tree and pack them into a zip.

    Args:
        service: Authenticated Drive API service.
        folder_name: Name for the zip file (without extension).
        files: List of file metadata dicts to include.
        dest_dir: Where to save the zip. Defaults to current working directory.

    Returns:
        Path to the created zip file.
    """
    ensure_tmp_dir()
    if dest_dir is None:
        dest_dir = Path.cwd()
    dest_dir.mkdir(parents=True, exist_ok=True)

    zip_path = dest_dir / f"{folder_name}.zip"

    # Build a path mapping: resolve each file's relative path within the tree
    path_cache = {}

    with Progress(
        SpinnerColumn(),
        TextColumn("[bold blue]{task.description}"),
        BarColumn(),
        TextColumn("[green]{task.completed}/{task.total} files"),
        TransferSpeedColumn(),
    ) as progress:
        task = progress.add_task(
            f"Downloading {folder_name}", total=len(files), completed=0
        )

        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for f in files:
                file_id = f["id"]
                file_name = f["name"]

                # Build relative path inside zip
                rel_path = _build_relative_path(service, f, folder_name, path_cache)

                try:
                    request = service.files().get_media(fileId=file_id)
                    buffer = io.BytesIO()
                    downloader = MediaIoBaseDownload(buffer, request)
                    done = False
                    while not done:
                        status, done = downloader.next_chunk()

                    buffer.seek(0)
                    zf.writestr(rel_path, buffer.read())

                except Exception:
                    # Skip files that can't be downloaded (e.g. Google Workspace files)
                    pass

                progress.update(task, advance=1)

    return zip_path


def _build_relative_path(
    service, file: dict, root_name: str, cache: dict
) -> str:
    """Build a file's relative path within its repo folder for zip archiving."""
    parts = [file["name"]]
    parents = file.get("parents", [])

    while parents:
        parent_id = parents[0]

        if parent_id in cache:
            name = cache[parent_id]
            if name == root_name:
                break
            parts.append(name)
            # Look up this parent's parents
            parents = cache.get(f"{parent_id}_parents", [])
        else:
            try:
                parent = (
                    service.files()
                    .get(fileId=parent_id, fields="id, name, parents")
                    .execute()
                )
                name = parent.get("name", "Unknown")
                cache[parent_id] = name
                cache[f"{parent_id}_parents"] = parent.get("parents", [])
                if name == root_name:
                    break
                parts.append(name)
                parents = parent.get("parents", [])
            except Exception:
                break

    parts.reverse()
    return "/".join(parts)


def trash_folder(service, folder_id: str, files: list[dict]):
    """Trash an entire folder tree: trash all files, then the folder itself."""
    for f in files:
        try:
            service.files().update(
                fileId=f["id"], body={"trashed": True}
            ).execute()
        except Exception:
            pass

    # Trash the folder itself
    try:
        service.files().update(
            fileId=folder_id, body={"trashed": True}
        ).execute()
    except Exception:
        pass


def cleanup_tmp():
    """Remove all files in the tmp directory."""
    if TMP_DIR.exists():
        for f in TMP_DIR.iterdir():
            if f.is_file():
                f.unlink()
