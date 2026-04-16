"""GDrive Optimizer — Interactive CLI for scanning and optimizing Google Drive storage."""

import argparse
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich.prompt import Confirm, IntPrompt, Prompt
from rich.table import Table

from .auth import get_drive_service
from .compressor import compress_file, is_compressible
from .drive_ops import (
    cleanup_tmp,
    download_file,
    download_folder_as_zip,
    get_folder_path,
    trash_file,
    trash_folder,
    upload_replacement,
)
from .duplicates import analyze_all
from .repo_detector import detect_repo_folders
from .scanner import find_large_files, format_size, scan_drive

console = Console()

BANNER = r"""
  ╔═══════════════════════════════════════════╗
  ║         [bold cyan]GDrive Optimizer[/bold cyan]                  ║
  ║   Scan · Compress · Deduplicate           ║
  ╚═══════════════════════════════════════════╝
"""


def display_large_files(large_files: list[dict], service, folder_cache: dict):
    """Display a table of large files."""
    if not large_files:
        console.print("[green]No large files found above the threshold.[/green]")
        return

    table = Table(title="Large Files", show_lines=True)
    table.add_column("#", style="dim", width=4)
    table.add_column("File Name", style="cyan", max_width=40)
    table.add_column("Size", style="red", justify="right")
    table.add_column("Type", style="yellow")
    table.add_column("Location", style="blue", max_width=35)
    table.add_column("Compressible", style="green", justify="center")
    table.add_column("Link", style="dim", max_width=45, no_wrap=True)

    for i, f in enumerate(large_files, 1):
        path = get_folder_path(service, f, folder_cache)
        can_compress = "Yes" if is_compressible(f.get("mimeType", ""), f["name"]) else "-"
        link = f.get("webViewLink", "")
        table.add_row(
            str(i),
            f["name"],
            format_size(f["size"]),
            f.get("mimeType", "unknown").split("/")[-1],
            path,
            can_compress,
            link,
        )

    console.print(table)
    console.print(
        f"\n[bold]Total: {len(large_files)} large files, "
        f"{format_size(sum(f['size'] for f in large_files))}[/bold]"
    )


def display_exact_duplicates(groups: list[dict], service, folder_cache: dict):
    """Display exact duplicate file groups."""
    if not groups:
        console.print("[green]No exact duplicates found.[/green]")
        return

    console.print(f"\n[bold red]Found {len(groups)} groups of exact duplicates:[/bold red]")

    for i, group in enumerate(groups, 1):
        original = group["original"]
        console.print(
            f"\n[bold]Group {i}[/bold] — "
            f"[yellow]Wasted: {format_size(group['wasted_bytes'])}[/yellow]"
        )

        table = Table(show_lines=True)
        table.add_column("Status", width=10)
        table.add_column("File Name", style="cyan", max_width=40)
        table.add_column("Size", style="red", justify="right")
        table.add_column("Location", style="blue", max_width=35)
        table.add_column("Link", style="dim", max_width=45, no_wrap=True)

        orig_path = get_folder_path(service, original, folder_cache)
        table.add_row("[green]KEEP[/green]", original["name"], format_size(original["size"]), orig_path, original.get("webViewLink", ""))

        for dup in group["duplicates"]:
            dup_path = get_folder_path(service, dup, folder_cache)
            table.add_row("[red]DUPLICATE[/red]", dup["name"], format_size(dup["size"]), dup_path, dup.get("webViewLink", ""))

        console.print(table)

    total_wasted = sum(g["wasted_bytes"] for g in groups)
    console.print(f"\n[bold]Total recoverable from exact duplicates: {format_size(total_wasted)}[/bold]")


def display_copy_patterns(groups: list[dict], service, folder_cache: dict):
    """Display copy-pattern file groups."""
    if not groups:
        console.print("[green]No copy-pattern files found.[/green]")
        return

    console.print(f"\n[bold yellow]Found {len(groups)} copy-pattern groups:[/bold yellow]")

    for i, group in enumerate(groups, 1):
        console.print(
            f"\n[bold]Group {i}[/bold] — Original: [cyan]{group['inferred_original']}[/cyan] — "
            f"[yellow]Wasted: {format_size(group['wasted_bytes'])}[/yellow]"
        )

        table = Table(show_lines=True)
        table.add_column("Status", width=10)
        table.add_column("File Name", style="cyan", max_width=40)
        table.add_column("Size", style="red", justify="right")
        table.add_column("Location", style="blue", max_width=35)
        table.add_column("Link", style="dim", max_width=45, no_wrap=True)

        if group["original"]:
            orig = group["original"]
            orig_path = get_folder_path(service, orig, folder_cache)
            table.add_row("[green]ORIGINAL[/green]", orig["name"], format_size(orig["size"]), orig_path, orig.get("webViewLink", ""))

        for copy in group["copies"]:
            copy_path = get_folder_path(service, copy, folder_cache)
            table.add_row("[yellow]COPY[/yellow]", copy["name"], format_size(copy["size"]), copy_path, copy.get("webViewLink", ""))

        console.print(table)

    total_wasted = sum(g["wasted_bytes"] for g in groups)
    console.print(f"\n[bold]Total recoverable from copy patterns: {format_size(total_wasted)}[/bold]")


def display_name_duplicates(groups: list[dict], service, folder_cache: dict):
    """Display name-duplicate file groups."""
    if not groups:
        console.print("[green]No name duplicates across folders found.[/green]")
        return

    console.print(f"\n[bold magenta]Found {len(groups)} files duplicated across folders:[/bold magenta]")

    for i, group in enumerate(groups, 1):
        console.print(
            f"\n[bold]Group {i}[/bold] — [cyan]{group['name']}[/cyan] — "
            f"[yellow]Total: {format_size(group['total_bytes'])}[/yellow]"
        )

        table = Table(show_lines=True)
        table.add_column("File Name", style="cyan", max_width=40)
        table.add_column("Size", style="red", justify="right")
        table.add_column("Location", style="blue", max_width=35)
        table.add_column("Modified", style="dim")
        table.add_column("Link", style="dim", max_width=45, no_wrap=True)

        for f in group["files"]:
            path = get_folder_path(service, f, folder_cache)
            modified = f.get("modifiedTime", "unknown")[:10]
            table.add_row(f["name"], format_size(f["size"]), path, modified, f.get("webViewLink", ""))

        console.print(table)


def interactive_compress(service, large_files: list[dict], dry_run: bool):
    """Interactively select and compress large files."""
    compressible = [f for f in large_files if is_compressible(f.get("mimeType", ""), f["name"])]
    if not compressible:
        console.print("[yellow]No compressible files found in the large files list.[/yellow]")
        return

    console.print(f"\n[bold]Compressible files ({len(compressible)}):[/bold]")
    for i, f in enumerate(compressible, 1):
        console.print(f"  {i}. [cyan]{f['name']}[/cyan] ({format_size(f['size'])})")

    selection = Prompt.ask(
        "\nEnter file numbers to compress (comma-separated, or 'all')",
        default="all",
    )

    if selection.strip().lower() == "all":
        selected = compressible
    else:
        try:
            indices = [int(x.strip()) - 1 for x in selection.split(",")]
            selected = [compressible[i] for i in indices if 0 <= i < len(compressible)]
        except (ValueError, IndexError):
            console.print("[red]Invalid selection.[/red]")
            return

    if not selected:
        return

    if dry_run:
        console.print(f"\n[yellow][DRY RUN] Would compress {len(selected)} files.[/yellow]")
        return

    if not Confirm.ask(f"\nCompress {len(selected)} files?"):
        return

    # Filter out non-owned files upfront
    owned = []
    for f in selected:
        if not f.get("ownedByMe", True):
            console.print(f"  [yellow]Skipped (not owned): {f['name']}[/yellow]")
        else:
            owned.append(f)

    if not owned:
        console.print("[yellow]No owned files to compress.[/yellow]")
        return

    parallel = len(owned) > 1
    workers = min(4, len(owned)) if parallel else 1

    if parallel:
        console.print(f"\n[bold]Compressing {len(owned)} files in parallel ({workers} workers)...[/bold]")
    else:
        console.print(f"\n[bold]Compressing 1 file...[/bold]")

    lock = threading.Lock()
    total_saved = 0
    completed = 0

    def _compress_one(f: dict) -> tuple[str, int]:
        """Download, compress, upload a single file. Returns (name, bytes_saved)."""
        nonlocal total_saved, completed
        name = f["name"]

        local_path = download_file(service, f["id"], name, unique=True, quiet=parallel)
        result = compress_file(local_path)

        if result is None:
            local_path.unlink(missing_ok=True)
            with lock:
                completed += 1
                console.print(
                    f"  [{completed}/{len(owned)}] [yellow]Skipped — savings <10%: {name}[/yellow]"
                )
            return (name, 0)

        compressed_path, original_size, new_size = result
        saved = original_size - new_size

        upload_replacement(service, f["id"], compressed_path, quiet=parallel)

        local_path.unlink(missing_ok=True)
        compressed_path.unlink(missing_ok=True)

        with lock:
            total_saved += saved
            completed += 1
            console.print(
                f"  [{completed}/{len(owned)}] [green]{name}: "
                f"{format_size(original_size)} → {format_size(new_size)} "
                f"(saved {format_size(saved)})[/green]"
            )

        return (name, saved)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(_compress_one, f): f for f in owned}
        for future in as_completed(futures):
            f = futures[future]
            try:
                future.result()
            except Exception as e:
                with lock:
                    completed += 1
                    console.print(
                        f"  [{completed}/{len(owned)}] [red]Error: {f['name']}: {e}[/red]"
                    )

    console.print(f"\n[bold green]Total saved: {format_size(total_saved)}[/bold green]")
    cleanup_tmp()


def interactive_trash(service, groups: list[dict], group_type: str, dry_run: bool):
    """Interactively select duplicate/copy files to trash."""
    # Collect all trashable files
    trashable = []
    for group in groups:
        if group_type == "exact_duplicate":
            for dup in group["duplicates"]:
                trashable.append(dup)
        elif group_type == "copy_pattern":
            for copy in group["copies"]:
                trashable.append(copy)

    if not trashable:
        console.print("[yellow]No files to trash.[/yellow]")
        return

    console.print(f"\n[bold]Files that can be trashed ({len(trashable)}):[/bold]")
    for i, f in enumerate(trashable, 1):
        console.print(f"  {i}. [cyan]{f['name']}[/cyan] ({format_size(f['size'])})")

    selection = Prompt.ask(
        "\nEnter file numbers to trash (comma-separated, or 'all')",
        default="all",
    )

    if selection.strip().lower() == "all":
        selected = trashable
    else:
        try:
            indices = [int(x.strip()) - 1 for x in selection.split(",")]
            selected = [trashable[i] for i in indices if 0 <= i < len(trashable)]
        except (ValueError, IndexError):
            console.print("[red]Invalid selection.[/red]")
            return

    if not selected:
        return

    est_freed = sum(f["size"] for f in selected)

    if dry_run:
        console.print(
            f"\n[yellow][DRY RUN] Would trash {len(selected)} files, "
            f"freeing {format_size(est_freed)}.[/yellow]"
        )
        return

    if not Confirm.ask(
        f"\nTrash {len(selected)} files ({format_size(est_freed)})? "
        "Files are recoverable from Drive trash for 30 days."
    ):
        return

    # Filter out non-owned files
    owned = []
    for f in selected:
        if not f.get("ownedByMe", True):
            console.print(f"  [yellow]Skipped (not owned): {f['name']}[/yellow]")
        else:
            owned.append(f)

    if not owned:
        console.print("[yellow]No owned files to trash.[/yellow]")
        return

    total_freed = sum(f["size"] for f in owned)
    parallel = len(owned) > 1
    workers = min(8, len(owned)) if parallel else 1

    if parallel:
        console.print(f"\n[bold]Trashing {len(owned)} files in parallel ({workers} workers)...[/bold]")

    lock = threading.Lock()
    trashed_count = 0
    completed = 0

    def _trash_one(f: dict):
        nonlocal trashed_count, completed
        trash_file(service, f["id"])
        with lock:
            trashed_count += 1
            completed += 1
            console.print(f"  [{completed}/{len(owned)}] [red]Trashed:[/red] {f['name']}")

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(_trash_one, f): f for f in owned}
        for future in as_completed(futures):
            f = futures[future]
            try:
                future.result()
            except Exception as e:
                with lock:
                    completed += 1
                    console.print(
                        f"  [{completed}/{len(owned)}] [red]Failed: {f['name']}: {e}[/red]"
                    )

    console.print(
        f"\n[bold green]Trashed {trashed_count} files, freed {format_size(total_freed)}[/bold green]"
    )


def display_repo_folders(repos: list[dict]):
    """Display detected repo/program folders."""
    if not repos:
        console.print("[green]No program/repo folders detected.[/green]")
        return

    console.print(f"\n[bold magenta]Found {len(repos)} program/repo folders:[/bold magenta]")

    table = Table(title="Program / Repo Folders", show_lines=True)
    table.add_column("#", style="dim", width=4)
    table.add_column("Folder Name", style="cyan", max_width=30)
    table.add_column("Total Size", style="red", justify="right")
    table.add_column("Files", style="yellow", justify="right")
    table.add_column("Signatures", style="green", max_width=35)
    table.add_column("Heavy Dirs", style="red", max_width=25)
    table.add_column("Link", style="dim", max_width=45, no_wrap=True)

    for i, repo in enumerate(repos, 1):
        sigs = ", ".join(repo["signatures_found"][:5])
        if len(repo["signatures_found"]) > 5:
            sigs += f" (+{len(repo['signatures_found']) - 5})"
        heavy = ", ".join(repo["heavy_dirs_found"]) if repo["heavy_dirs_found"] else "-"
        table.add_row(
            str(i),
            repo["folder_name"],
            format_size(repo["total_size"]),
            str(repo["file_count"]),
            sigs,
            heavy,
            repo.get("folder_link", ""),
        )

    console.print(table)

    total_size = sum(r["total_size"] for r in repos)
    console.print(f"\n[bold]Total space used by repos: {format_size(total_size)}[/bold]")


def interactive_export_repos(service, repos: list[dict], dry_run: bool):
    """Interactively select repo folders to export as zip and trash from Drive."""
    if not repos:
        console.print("[yellow]No repo folders detected.[/yellow]")
        return

    console.print(f"\n[bold]Detected repos ({len(repos)}):[/bold]")
    for i, repo in enumerate(repos, 1):
        console.print(
            f"  {i}. [cyan]{repo['folder_name']}[/cyan] — "
            f"{format_size(repo['total_size'])} ({repo['file_count']} files)"
        )

    selection = Prompt.ask(
        "\nEnter folder numbers to export & trash (comma-separated, or 'all')",
        default="all",
    )

    if selection.strip().lower() == "all":
        selected = repos
    else:
        try:
            indices = [int(x.strip()) - 1 for x in selection.split(",")]
            selected = [repos[i] for i in indices if 0 <= i < len(repos)]
        except (ValueError, IndexError):
            console.print("[red]Invalid selection.[/red]")
            return

    if not selected:
        return

    total_size = sum(r["total_size"] for r in selected)

    if dry_run:
        console.print(
            f"\n[yellow][DRY RUN] Would export {len(selected)} repos "
            f"({format_size(total_size)}) as zip files and trash from Drive.[/yellow]"
        )
        return

    # Ask where to save
    default_dest = str(Path.home() / "Downloads")
    dest = Prompt.ask("Save zip files to", default=default_dest)
    dest_path = Path(dest)

    console.print(
        f"\n[bold]This will:[/bold]\n"
        f"  1. Download {len(selected)} repo(s) as zip files to [cyan]{dest_path}[/cyan]\n"
        f"  2. Trash the source folders from Google Drive\n"
        f"  [dim](Drive trash is recoverable for 30 days)[/dim]\n"
        f"\n  Total size: [red]{format_size(total_size)}[/red]"
    )

    if not Confirm.ask("\nProceed?"):
        return

    parallel = len(selected) > 1
    workers = min(3, len(selected)) if parallel else 1

    if parallel:
        console.print(
            f"\n[bold]Exporting {len(selected)} repos in parallel ({workers} workers)...[/bold]"
        )

    lock = threading.Lock()
    completed = 0

    def _export_one(repo: dict):
        nonlocal completed
        name = repo["folder_name"]

        zip_path = download_folder_as_zip(
            service, name, repo["files"], dest_path
        )
        with lock:
            console.print(f"  [green]Saved: {zip_path}[/green]")

        trash_folder(service, repo["folder_id"], repo["files"])
        with lock:
            completed += 1
            console.print(
                f"  [{completed}/{len(selected)}] [red]Trashed {name} from Drive.[/red]"
            )

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(_export_one, r): r for r in selected}
        for future in as_completed(futures):
            repo = futures[future]
            try:
                future.result()
            except Exception as e:
                with lock:
                    completed += 1
                    console.print(
                        f"  [{completed}/{len(selected)}] "
                        f"[red]Error ({repo['folder_name']}): {e}[/red]"
                    )

    console.print(f"\n[bold green]Done! Freed {format_size(total_size)} from Drive.[/bold green]")


def show_summary(
    large_files: list[dict],
    analysis: dict,
    repos: list[dict] = None,
):
    """Show a summary panel of all findings."""
    exact_wasted = sum(g["wasted_bytes"] for g in analysis["exact_duplicates"])
    copy_wasted = sum(g["wasted_bytes"] for g in analysis["copy_patterns"])
    large_total = sum(f["size"] for f in large_files)
    compressible_total = sum(
        f["size"] for f in large_files
        if is_compressible(f.get("mimeType", ""), f["name"])
    )

    repo_total = sum(r["total_size"] for r in repos) if repos else 0
    repo_count = len(repos) if repos else 0

    summary = (
        f"[bold]Large files:[/bold] {len(large_files)} files, {format_size(large_total)}\n"
        f"[bold]Compressible:[/bold] {format_size(compressible_total)} (images/PDFs/videos)\n"
        f"[bold]Exact duplicates:[/bold] {len(analysis['exact_duplicates'])} groups, "
        f"{format_size(exact_wasted)} recoverable\n"
        f"[bold]Copy patterns:[/bold] {len(analysis['copy_patterns'])} groups, "
        f"{format_size(copy_wasted)} recoverable\n"
        f"[bold]Name duplicates:[/bold] {len(analysis['name_duplicates'])} groups across folders\n"
        f"[bold]Repo/program folders:[/bold] {repo_count} detected, "
        f"{format_size(repo_total)} exportable\n"
        f"\n[bold green]Estimated total savings: "
        f"{format_size(exact_wasted + copy_wasted + repo_total)}+ "
        f"(duplicates + repos) + compression savings[/bold green]"
    )

    console.print(Panel(summary, title="[bold]Scan Summary[/bold]", border_style="cyan"))


def main_menu(service, files, large_files, analysis, repos, folder_cache, dry_run):
    """Interactive main menu loop."""
    while True:
        console.print("\n[bold]What would you like to do?[/bold]")
        console.print("  1.  View large files")
        console.print("  2.  View exact duplicates")
        console.print("  3.  View copy-pattern files")
        console.print("  4.  View name duplicates across folders")
        console.print("  5.  View repo/program folders")
        console.print("  6.  Compress large files")
        console.print("  7.  Trash exact duplicates")
        console.print("  8.  Trash copy-pattern files")
        console.print("  9.  Export repos as zip & trash from Drive")
        console.print("  10. Show summary")
        console.print("  11. Exit")

        choice = Prompt.ask(
            "\nChoice",
            choices=["1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11"],
        )

        if choice == "1":
            display_large_files(large_files, service, folder_cache)
        elif choice == "2":
            display_exact_duplicates(analysis["exact_duplicates"], service, folder_cache)
        elif choice == "3":
            display_copy_patterns(analysis["copy_patterns"], service, folder_cache)
        elif choice == "4":
            display_name_duplicates(analysis["name_duplicates"], service, folder_cache)
        elif choice == "5":
            display_repo_folders(repos)
        elif choice == "6":
            interactive_compress(service, large_files, dry_run)
        elif choice == "7":
            interactive_trash(service, analysis["exact_duplicates"], "exact_duplicate", dry_run)
        elif choice == "8":
            interactive_trash(service, analysis["copy_patterns"], "copy_pattern", dry_run)
        elif choice == "9":
            interactive_export_repos(service, repos, dry_run)
        elif choice == "10":
            show_summary(large_files, analysis, repos)
        elif choice == "11":
            console.print("[bold]Goodbye![/bold]")
            break


def main():
    parser = argparse.ArgumentParser(
        description="GDrive Optimizer — Scan, compress, and deduplicate your Google Drive."
    )
    parser.add_argument(
        "--threshold", type=float, default=50,
        help="Size threshold in MB for large file detection (default: 50)",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Preview actions without making changes",
    )
    parser.add_argument(
        "--mode", choices=["all", "large", "duplicates"],
        default="all",
        help="Scan mode: all, large (files only), duplicates (only)",
    )
    args = parser.parse_args()

    console.print(BANNER)

    # Authenticate
    console.print("[bold]Connecting to Google Drive...[/bold]")
    try:
        service = get_drive_service()
    except FileNotFoundError as e:
        console.print(f"[red]{e}[/red]")
        sys.exit(1)
    except Exception as e:
        console.print(f"[red]Authentication failed: {e}[/red]")
        sys.exit(1)

    console.print("[green]Connected![/green]\n")

    # Scan
    files = scan_drive(service)
    console.print(f"[green]Found {len(files)} files in Drive.[/green]\n")

    if not files:
        console.print("[yellow]No files found. Your Drive may be empty or all files are Google Workspace types.[/yellow]")
        return

    # Analyze
    large_files = []
    analysis = {"exact_duplicates": [], "name_duplicates": [], "copy_patterns": []}

    if args.mode in ("all", "large"):
        large_files = find_large_files(files, args.threshold)
        console.print(f"[bold]Large files (>{args.threshold} MB):[/bold] {len(large_files)} found")

    if args.mode in ("all", "duplicates"):
        analysis = analyze_all(files)
        console.print(f"[bold]Exact duplicates:[/bold] {len(analysis['exact_duplicates'])} groups")
        console.print(f"[bold]Copy patterns:[/bold] {len(analysis['copy_patterns'])} groups")
        console.print(f"[bold]Name duplicates:[/bold] {len(analysis['name_duplicates'])} groups")

    # Detect repo/program folders
    repos = []
    if args.mode == "all":
        console.print("\n[bold]Scanning for repo/program folders...[/bold]")
        repos = detect_repo_folders(files, service)
        console.print(f"[bold]Repo/program folders:[/bold] {len(repos)} detected")

    if args.dry_run:
        console.print("\n[yellow][DRY RUN MODE — no changes will be made][/yellow]")

    # Show summary and enter interactive menu
    folder_cache = {}
    show_summary(large_files, analysis, repos)
    main_menu(service, files, large_files, analysis, repos, folder_cache, args.dry_run)


if __name__ == "__main__":
    main()
