# GDrive Optimizer

A Python CLI tool that scans your Google Drive to find space-saving opportunities — large compressible files, exact duplicates, and "copy" pattern files — then lets you act on them interactively.

## Features

- **Large File Scanner** — Finds files above a configurable size threshold, suggests compression
- **Duplicate Detector** — Finds exact duplicates (by content hash) across folders
- **Copy Pattern Detector** — Catches files like `Copy of report.pdf`, `photo (1).jpg`, `doc - Copy.pdf`
- **Smart Compression** — Images (Pillow), PDFs (pikepdf), Videos (ffmpeg)
- **Safe Operations** — All removals go to trash (recoverable for 30 days), preview before executing

## Prerequisites

- Python 3.9+
- ffmpeg (for video compression): `winget install ffmpeg`
- A Google Cloud project with the Drive API enabled

## Setup

### 1. Google Cloud Credentials

1. Go to [Google Cloud Console](https://console.cloud.google.com/)
2. Create a new project (or use an existing one)
3. Enable the **Google Drive API**
4. Go to **Credentials** → **Create Credentials** → **OAuth 2.0 Client ID**
5. Choose **Desktop app** as the application type
6. Download the JSON file and save it as `credentials.json` in the project root

### 2. Install Dependencies

```bash
pip install -r requirements.txt
```

### 3. Run

```bash
# Full interactive scan
python -m src.main

# Scan with custom size threshold (in MB)
python -m src.main --threshold 100

# Dry run (no changes, just report)
python -m src.main --dry-run

# Scan large files only
python -m src.main --mode large

# Scan duplicates only
python -m src.main --mode duplicates
```

## How It Works

1. **Authenticate** — Opens a browser for Google OAuth2 login (first run only)
2. **Scan** — Indexes all files in your Drive with metadata (name, size, hash, location)
3. **Analyze** — Detects large files, exact duplicates, and copy-pattern files
4. **Suggest** — Displays results in interactive tables with estimated space savings
5. **Execute** — Compresses or trashes selected files after your confirmation

## Safety

- Files are **trashed**, never permanently deleted (recoverable for 30 days)
- Google Workspace files (Docs, Sheets, Slides) are skipped — they don't count toward storage
- All actions require explicit confirmation
- Use `--dry-run` to preview without making changes
