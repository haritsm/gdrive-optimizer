"""Detect program/repo folders in Google Drive by looking for signature files."""

from collections import defaultdict

# Files/folders whose presence signals a program or repo root
SIGNATURE_FILES = {
    # Git
    ".git", ".gitignore", ".gitmodules",
    # Node.js
    "package.json", "package-lock.json", "yarn.lock", "pnpm-lock.yaml",
    "node_modules",
    # Python
    "requirements.txt", "setup.py", "pyproject.toml", "Pipfile", "Pipfile.lock",
    "poetry.lock", "__pycache__", ".venv", "venv",
    # Rust
    "Cargo.toml", "Cargo.lock",
    # Go
    "go.mod", "go.sum",
    # Java / Kotlin / Gradle
    "pom.xml", "build.gradle", "build.gradle.kts", "gradlew", ".gradle",
    # .NET / C#
    ".sln", ".csproj",
    # PHP
    "composer.json", "composer.lock", "vendor",
    # Ruby
    "Gemfile", "Gemfile.lock",
    # Flutter / Dart
    "pubspec.yaml", "pubspec.lock",
    # General
    ".env", ".env.local", "Dockerfile", "docker-compose.yml", "docker-compose.yaml",
    "Makefile", "CMakeLists.txt",
}

# Heavy directories that are especially wasteful on Drive
HEAVY_DIRS = {
    "node_modules", ".git", "__pycache__", ".venv", "venv",
    "vendor", "target", "build", "dist", ".gradle",
    "bin", "obj", ".next", ".nuxt",
}


def detect_repo_folders(files: list[dict], service) -> list[dict]:
    """Detect folders that look like program/repo directories.

    Scans all files for signature filenames, then identifies their parent
    folders as repo roots. Calculates total size for each detected repo.

    Returns a list of dicts:
      - 'folder_id': Drive ID of the repo root folder
      - 'folder_name': name of the folder
      - 'folder_path': full path in Drive
      - 'signatures_found': list of signature files detected
      - 'files': all files under this folder
      - 'total_size': total bytes consumed
      - 'heavy_dirs_found': list of heavy directories detected
      - 'heavy_size': bytes consumed by heavy directories alone
    """
    # Build parent→children mapping and find signature files
    files_by_parent = defaultdict(list)
    signature_hits = defaultdict(set)

    for f in files:
        parents = f.get("parents", [])
        if parents:
            parent_id = parents[0]
            files_by_parent[parent_id].append(f)

            # Check if this file's name matches a signature
            name = f["name"]
            if name in SIGNATURE_FILES or name.endswith((".sln", ".csproj")):
                signature_hits[parent_id].add(name)

    # Also check for heavy directories (they're folders, so look in all files list)
    folder_names = {}
    heavy_dir_hits = defaultdict(set)
    for f in files:
        parents = f.get("parents", [])
        if parents:
            parent_id = parents[0]
            if f["name"] in HEAVY_DIRS:
                heavy_dir_hits[parent_id].add(f["name"])

    # Filter to folders with at least 2 signature hits (reduce false positives)
    repo_parent_ids = {
        pid for pid, sigs in signature_hits.items()
        if len(sigs) >= 2
    }

    if not repo_parent_ids:
        return []

    # Resolve folder names and paths
    folder_cache = {}
    repos = []

    for folder_id in repo_parent_ids:
        try:
            folder_meta = (
                service.files()
                .get(fileId=folder_id, fields="id, name, parents, webViewLink")
                .execute()
            )
        except Exception:
            continue

        folder_name = folder_meta.get("name", "Unknown")

        # Collect all files in this folder tree
        tree_files = _collect_tree_files(folder_id, files_by_parent)
        total_size = sum(f["size"] for f in tree_files)

        # Calculate heavy dir sizes
        heavy_found = heavy_dir_hits.get(folder_id, set())
        heavy_file_ids = set()
        heavy_size = 0
        for f in tree_files:
            # Check if any ancestor is a heavy dir
            if f["name"] in HEAVY_DIRS:
                # This is a heavy dir entry itself — find all children
                sub_files = _collect_tree_files(f.get("id", ""), files_by_parent)
                heavy_size += sum(sf["size"] for sf in sub_files)
                heavy_found.add(f["name"])

        repos.append({
            "folder_id": folder_id,
            "folder_name": folder_name,
            "folder_link": folder_meta.get("webViewLink", ""),
            "signatures_found": sorted(signature_hits[folder_id]),
            "files": tree_files,
            "file_count": len(tree_files),
            "total_size": total_size,
            "heavy_dirs_found": sorted(heavy_found),
            "heavy_size": heavy_size,
        })

    repos.sort(key=lambda r: r["total_size"], reverse=True)
    return repos


def _collect_tree_files(
    folder_id: str, files_by_parent: dict[str, list[dict]]
) -> list[dict]:
    """Recursively collect all files under a folder."""
    result = []
    stack = [folder_id]
    visited = set()

    while stack:
        current = stack.pop()
        if current in visited:
            continue
        visited.add(current)

        children = files_by_parent.get(current, [])
        for child in children:
            result.append(child)
            # If this child is also a parent of other files, traverse into it
            if child["id"] in files_by_parent:
                stack.append(child["id"])

    return result
