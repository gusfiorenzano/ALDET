#!/usr/bin/env python3
"""
Changelog helpers for ALDET, built on CHANGELOG.md's "## Unreleased" and
"## What's New in v<version> (...)" sections.

    python _internal/bin/changelog.py draft
        Prints one changelog-style bullet per commit since the last version tag
        (merges left out), to paste into "## Unreleased" and polish by hand.

    python _internal/bin/changelog.py notes [VERSION] [--out FILE]
        Prints the CHANGELOG.md section of VERSION (default: APP_VERSION_NUMBER in
        launcher.py): "## What's New in v<VERSION>", or "## Unreleased" when that
        section does not exist yet. Exit code 1 when neither has any text.
        GitHub Actions uses it as the body of the release.

Releasing: rename "## Unreleased" to "## What's New in v<version> (<Stage>)", bump
APP_VERSION_NUMBER in _internal/src/launcher.py, and merge develop into main.
"""

import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
CHANGELOG = ROOT_DIR / "CHANGELOG.md"
LAUNCHER = ROOT_DIR / "_internal" / "src" / "launcher.py"


def app_version() -> str:
    text = LAUNCHER.read_text(encoding="utf-8")
    return re.search(r'^APP_VERSION_NUMBER = "([^"]+)"', text, re.M).group(1)


def changelog_section(title_pattern: str) -> str | None:
    """Body of the first "## " section whose title matches title_pattern, or None."""
    lines = CHANGELOG.read_text(encoding="utf-8").splitlines()
    for start, line in enumerate(lines):
        if line.startswith("## ") and re.fullmatch(title_pattern, line[3:].strip()):
            body = []
            for next_line in lines[start + 1:]:
                if next_line.startswith("## "):
                    break
                body.append(next_line)
            text = "\n".join(body).strip()
            return re.sub(r"\n-{3,}\s*$", "", text).strip()  # drop a trailing "---" rule
    return None


def notes(version: str) -> str | None:
    section = changelog_section(rf"What's New in v{re.escape(version)}\b.*")
    return section if section else changelog_section(r"Unreleased")


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT_DIR, check=True, capture_output=True, text=True).stdout


def draft() -> str:
    try:
        last_tag = git("describe", "--tags", "--abbrev=0", "--match", "v*").strip()
        span = f"{last_tag}..HEAD"
    except subprocess.CalledProcessError:
        last_tag, span = None, "HEAD"
    subjects = [s for s in git("log", "--no-merges", "--reverse", "--format=%s", span).splitlines() if s.strip()]
    out = [f"<!-- {len(subjects)} commit(s) since {last_tag or 'the first commit'} -->"]
    for subject in subjects:
        topic, sep, detail = subject.partition(": ")
        bullet = f"- **{topic}** — {detail[:1].upper()}{detail[1:]}." if sep else f"- {subject}."
        out.append(bullet)
    return "\n".join(out)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("draft", help="bullets from the commits since the last version tag")
    notes_cmd = sub.add_parser("notes", help="CHANGELOG.md section of a version, for the release body")
    notes_cmd.add_argument("version", nargs="?", help="e.g. 2.6.0 (default: launcher.py's version)")
    notes_cmd.add_argument("--out", type=Path, help="write to this file instead of printing")
    args = parser.parse_args()

    if args.command == "draft":
        print(draft())
        return 0
    version = (args.version or app_version()).lstrip("v").split("-")[0]
    text = notes(version)
    if not text:
        print(f"[changelog] CHANGELOG.md has no 'What's New in v{version}' or 'Unreleased' text.", file=sys.stderr)
        return 1
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8")
    else:
        sys.stdout.reconfigure(encoding="utf-8")
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
