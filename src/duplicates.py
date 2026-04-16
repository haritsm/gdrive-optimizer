"""Detect duplicate files and copy-pattern filenames in Google Drive."""

import os
import re
from collections import defaultdict

# Patterns that indicate a file is a copy
COPY_PATTERNS = [
    # "Copy of filename.ext"
    re.compile(r"^Copy of (.+)$", re.IGNORECASE),
    # "filename (1).ext", "filename (2).ext", etc.
    re.compile(r"^(.+?)\s*\((\d+)\)(\.[^.]+)$"),
    # "filename - Copy.ext", "filename - Copy (2).ext"
    re.compile(r"^(.+?)\s*-\s*Copy(?:\s*\((\d+)\))?(\.[^.]+)$", re.IGNORECASE),
    # "filename copy.ext", "filename copy 1.ext", "filename copy 2.ext"
    re.compile(r"^(.+?)\s+copy\s*(\d*)(\.[^.]+)$", re.IGNORECASE),
]


def _normalize_name(name: str) -> str:
    """Normalize a filename for grouping: lowercase, strip extra whitespace."""
    return " ".join(name.lower().strip().split())


def _extract_original_name(name: str) -> str | None:
    """Try to extract the original filename from a copy-pattern name.

    Returns the reconstructed original name, or None if no pattern matches.
    """
    for i, pattern in enumerate(COPY_PATTERNS):
        match = pattern.match(name)
        if not match:
            continue

        if i == 0:
            # "Copy of filename.ext" → "filename.ext"
            return match.group(1)
        elif i == 1:
            # "filename (1).ext" → "filename.ext"
            base = match.group(1).rstrip()
            ext = match.group(3)
            return base + ext
        elif i == 2:
            # "filename - Copy.ext" → "filename.ext"
            base = match.group(1).rstrip()
            ext = match.group(3)
            return base + ext
        elif i == 3:
            # "filename copy 1.ext" → "filename.ext"
            base = match.group(1).rstrip()
            ext = match.group(3)
            return base + ext

    return None


def find_exact_duplicates(files: list[dict]) -> list[dict]:
    """Find files with identical content (same md5Checksum).

    Returns groups where each group has:
      - 'original': the file to keep (oldest modification time)
      - 'duplicates': list of duplicate files
      - 'wasted_bytes': total size that can be recovered
    """
    by_hash = defaultdict(list)
    for f in files:
        md5 = f.get("md5Checksum")
        if md5 and f["size"] > 0:
            by_hash[md5].append(f)

    groups = []
    for md5, file_group in by_hash.items():
        if len(file_group) < 2:
            continue

        # Keep the oldest file as the original
        file_group.sort(key=lambda f: f.get("modifiedTime", ""))
        original = file_group[0]
        duplicates = file_group[1:]

        groups.append({
            "type": "exact_duplicate",
            "original": original,
            "duplicates": duplicates,
            "wasted_bytes": sum(d["size"] for d in duplicates),
        })

    groups.sort(key=lambda g: g["wasted_bytes"], reverse=True)
    return groups


def find_name_duplicates(files: list[dict]) -> list[dict]:
    """Find files with the same name in different folders.

    Returns groups where each group has:
      - 'name': the shared filename
      - 'files': list of files with that name
      - 'total_bytes': total size of all copies
    """
    by_name = defaultdict(list)
    for f in files:
        normalized = _normalize_name(f["name"])
        by_name[normalized].append(f)

    groups = []
    for name, file_group in by_name.items():
        if len(file_group) < 2:
            continue

        # Check that files are in different folders
        parent_sets = {
            tuple(f.get("parents", [])) for f in file_group
        }
        if len(parent_sets) < 2:
            continue

        groups.append({
            "type": "name_duplicate",
            "name": file_group[0]["name"],
            "files": file_group,
            "total_bytes": sum(f["size"] for f in file_group),
        })

    groups.sort(key=lambda g: g["total_bytes"], reverse=True)
    return groups


def find_copy_patterns(files: list[dict]) -> list[dict]:
    """Find files that match copy naming patterns.

    Returns groups where each group has:
      - 'original_name': the inferred original filename
      - 'original': the original file (if found), or None
      - 'copies': list of copy-pattern files
      - 'wasted_bytes': total size of copies that could be removed
    """
    copies_found = []
    originals_by_name = {}

    # Build lookup of all files by normalized name
    for f in files:
        originals_by_name[_normalize_name(f["name"])] = f

    # Find files matching copy patterns
    for f in files:
        original_name = _extract_original_name(f["name"])
        if original_name:
            copies_found.append((original_name, f))

    # Group copies by their inferred original name
    by_original = defaultdict(list)
    for original_name, copy_file in copies_found:
        by_original[_normalize_name(original_name)].append(copy_file)

    groups = []
    for norm_name, copy_files in by_original.items():
        original = originals_by_name.get(norm_name)
        groups.append({
            "type": "copy_pattern",
            "original_name": copy_files[0]["name"],  # representative name
            "inferred_original": norm_name,
            "original": original,
            "copies": copy_files,
            "wasted_bytes": sum(c["size"] for c in copy_files),
        })

    groups.sort(key=lambda g: g["wasted_bytes"], reverse=True)
    return groups


def analyze_all(files: list[dict]) -> dict:
    """Run all duplicate detection analyses and return combined results."""
    return {
        "exact_duplicates": find_exact_duplicates(files),
        "name_duplicates": find_name_duplicates(files),
        "copy_patterns": find_copy_patterns(files),
    }
