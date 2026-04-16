"""Scan Google Drive and build a file index."""

from rich.progress import Progress, SpinnerColumn, TextColumn

# Google Workspace MIME types — these don't count toward storage quota
WORKSPACE_MIMES = {
    "application/vnd.google-apps.document",
    "application/vnd.google-apps.spreadsheet",
    "application/vnd.google-apps.presentation",
    "application/vnd.google-apps.form",
    "application/vnd.google-apps.drawing",
    "application/vnd.google-apps.site",
    "application/vnd.google-apps.script",
    "application/vnd.google-apps.folder",
    "application/vnd.google-apps.shortcut",
}

FILE_FIELDS = (
    "id, name, size, mimeType, md5Checksum, parents, "
    "modifiedTime, webViewLink, trashed, ownedByMe"
)


def scan_drive(service) -> list[dict]:
    """Scan all files in Google Drive and return a list of file metadata dicts."""
    all_files = []
    page_token = None

    with Progress(
        SpinnerColumn(),
        TextColumn("[bold blue]Scanning Drive... [green]{task.completed} files found"),
        transient=True,
    ) as progress:
        task = progress.add_task("Scanning", total=None)

        while True:
            response = (
                service.files()
                .list(
                    q="trashed = false",
                    spaces="drive",
                    fields=f"nextPageToken, files({FILE_FIELDS})",
                    pageSize=1000,
                    pageToken=page_token,
                )
                .execute()
            )

            files = response.get("files", [])
            for f in files:
                # Skip Google Workspace native files and folders
                if f.get("mimeType") in WORKSPACE_MIMES:
                    continue
                # Normalize size to int (some files may not have size field)
                f["size"] = int(f.get("size", 0))
                all_files.append(f)

            progress.update(task, completed=len(all_files))

            page_token = response.get("nextPageToken")
            if not page_token:
                break

    return all_files


def find_large_files(files: list[dict], threshold_mb: float = 50) -> list[dict]:
    """Return files larger than threshold_mb, sorted by size descending."""
    threshold_bytes = threshold_mb * 1024 * 1024
    large = [f for f in files if f["size"] >= threshold_bytes]
    large.sort(key=lambda f: f["size"], reverse=True)
    return large


def format_size(size_bytes: int) -> str:
    """Format byte count to human-readable string."""
    if size_bytes < 1024:
        return f"{size_bytes} B"
    elif size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    elif size_bytes < 1024 * 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.1f} MB"
    else:
        return f"{size_bytes / (1024 * 1024 * 1024):.2f} GB"
