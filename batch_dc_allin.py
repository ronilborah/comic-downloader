#!/usr/bin/env python3
"""
Batch downloader for DC All In mainline series.
Searches getcomics.org, prefers TPBs over single issues, and downloads as PDF.
"""
import sys
import os

# Ensure cli.py can be imported
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from cli import search_comics_all, classify_title, download_many, console

DEST = "./downloads/DC All In - Mainline"
FMT = "pdf"

# ── Mainline series to search ─────────────────────────────────────────────────
# Each entry: (display_name, search_term, required_keywords, excluded_keywords)
SERIES = [
    (
        "Batman (Zdarsky / Loeb & Lee Hush 2)",
        "Batman 2024",
        ["batman"],
        ["absolute", "beyond", "superman/batman", "lego", "batman/superman",
         "catwoman", "adventures", "brave and the bold", "arkham", "fortnite",
         "teenage mutant", "spawn", "dark knights"],
    ),
    (
        "Batman (Matt Fraction run)",
        "Batman Fraction",
        ["batman"],
        ["absolute", "beyond", "superman/batman", "lego", "batman/superman",
         "adventures", "brave and the bold", "arkham", "fortnite",
         "teenage mutant", "spawn", "dark knights"],
    ),
    (
        "Wonder Woman (Vol. 6 — Tom King)",
        "Wonder Woman 2024",
        ["wonder woman"],
        ["absolute", "adventures", "sensation comics", "legend of",
         "justice league"],
    ),
    (
        "Nightwing (Vol. 4 — Dan Watters, All In era)",
        "Nightwing 2024",
        ["nightwing"],
        ["absolute", "adventures", "lego", "teen titans"],
    ),
    (
        "Nightwing (2025 issues)",
        "Nightwing 2025",
        ["nightwing"],
        ["absolute", "adventures", "lego", "teen titans"],
    ),
    (
        "Green Lantern (Vol. 7)",
        "Green Lantern 2024",
        ["green lantern"],
        ["absolute", "adventures", "lego", "planet of the apes"],
    ),
    (
        "The Flash (Vol. 6 — Simon Spurrier)",
        "The Flash 2024",
        ["flash"],
        ["absolute", "adventures", "lego", "flashpoint"],
    ),
]


def is_relevant(title: str, required: list, excluded: list) -> bool:
    """Return True if the title matches required keywords and none of the excluded ones."""
    t = title.lower()
    if not any(kw in t for kw in required):
        return False
    if any(kw in t for kw in excluded):
        return False
    return True


def main():
    console.rule("[bold red]DC All In — Mainline Batch Downloader[/bold red]")
    console.print()
    console.print("[dim]Strategy: TPBs/collections preferred → single issues as fallback[/dim]")
    console.print(f"[dim]Format: PDF  |  Destination: {DEST}[/dim]")
    console.print()

    all_tpbs = []        # (title, url, img) tuples — collections
    all_singles = []     # (title, url, img) tuples — single issues (fallback)
    series_breakdown = []  # for the summary display

    for series_name, search_term, required, excluded in SERIES:
        console.rule(f"[bold cyan]{series_name}[/bold cyan]")
        results = search_comics_all(search_term)

        # Filter for relevance
        relevant = [
            (t, u, i) for t, u, i in results
            if is_relevant(t, required, excluded)
        ]

        if not relevant:
            console.print(f"[yellow]  No relevant results found for '{search_term}'.[/yellow]")
            series_breakdown.append((series_name, [], []))
            continue

        # Classify into TPBs vs singles
        tpbs = [(t, u, i) for t, u, i in relevant if classify_title(t) == "collection"]
        singles = [(t, u, i) for t, u, i in relevant if classify_title(t) == "single"]

        console.print(f"  Found [magenta]{len(tpbs)} TPB(s)[/magenta] and [blue]{len(singles)} single issue(s)[/blue]")

        if tpbs:
            console.print("  [green]Using TPBs:[/green]")
            for t, u, _ in tpbs:
                console.print(f"    {t}")
            all_tpbs.extend(tpbs)
        
        if not tpbs and singles:
            console.print("  [yellow][!] No TPBs found — will use single issues:[/yellow]")
            for t, u, _ in singles:
                console.print(f"    {t}")
            all_singles.extend(singles)

        series_breakdown.append((series_name, tpbs, singles))
        console.print()

    # ── Consolidated download list ──────────────────────────────────────────
    download_items = []
    
    console.print()
    console.rule("[bold green]Final Download List[/bold green]")
    console.print()

    idx = 1
    for series_name, tpbs, singles in series_breakdown:
        if not tpbs and not singles:
            console.print(f"  [dim]{series_name}: nothing found[/dim]")
            continue

        console.print(f"  [bold]{series_name}[/bold]")
        
        # Use TPBs if available, otherwise singles
        items = tpbs if tpbs else singles
        label = "Collection" if tpbs else "Issue"
        
        for t, u, i in items:
            console.print(f"    {label} {idx:>3}. {t}")
            download_items.append((t, u, i))
            idx += 1
        console.print()

    if not download_items:
        console.print("[red]No comics found to download. Exiting.[/red]")
        sys.exit(1)

    console.rule()
    console.print(
        f"\n[bold]Total: {len(download_items)} item(s)[/bold] "
        f"({len(all_tpbs)} TPBs + {len(all_singles)} singles)"
    )
    console.print(f"[dim]Destination: {DEST}  |  Format: {FMT}[/dim]\n")

    # ── Confirm ─────────────────────────────────────────────────────────────
    try:
        confirm = input("Proceed with download? [Y/n]: ").strip().lower()
    except (KeyboardInterrupt, EOFError):
        console.print("\n[yellow]Cancelled.[/yellow]")
        sys.exit(0)

    if confirm not in ("", "y", "yes"):
        console.print("[yellow]Cancelled.[/yellow]")
        sys.exit(0)

    # ── Download ────────────────────────────────────────────────────────────
    os.makedirs(DEST, exist_ok=True)
    download_many(download_items, DEST, fmt=FMT)
    console.print("\n[bold green]All done! Comics saved to:[/bold green]")
    console.print(f"    {os.path.abspath(DEST)}")


if __name__ == "__main__":
    main()
