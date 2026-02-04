#!/usr/bin/env python3
"""nextver — Automatic Semantic Version Calculator.

Zero-dependency CLI that reads your git log, parses conventional commits,
and tells you what the next version should be. Generates changelogs too.

Usage:
    python nextver.py                    # Show next version
    python nextver.py --changelog        # Generate changelog
    python nextver.py --dry-run          # Preview what would change
    python nextver.py --apply            # Update pyproject.toml + tag
    python nextver.py --from v1.0.0      # Override base version

Copyright 2026 Kris Kimmerle. MIT License.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any


VERSION = "0.1.0"


# ── Data structures ──────────────────────────────────────────────────────────

@dataclass
class SemVer:
    """Semantic version."""
    major: int = 0
    minor: int = 0
    patch: int = 0
    prerelease: str = ""

    @classmethod
    def parse(cls, version_str: str) -> SemVer:
        """Parse a version string like '1.2.3', 'v1.2.3', '1.2.3-rc.1'."""
        s = version_str.strip().lstrip("vV")
        pre = ""
        if "-" in s:
            s, pre = s.split("-", 1)
        parts = s.split(".")
        if len(parts) < 3:
            parts.extend(["0"] * (3 - len(parts)))
        try:
            return cls(
                major=int(parts[0]),
                minor=int(parts[1]),
                patch=int(parts[2]),
                prerelease=pre,
            )
        except (ValueError, IndexError):
            return cls()

    def bump_major(self) -> SemVer:
        return SemVer(self.major + 1, 0, 0)

    def bump_minor(self) -> SemVer:
        return SemVer(self.major, self.minor + 1, 0)

    def bump_patch(self) -> SemVer:
        return SemVer(self.major, self.minor, self.patch + 1)

    def __str__(self) -> str:
        base = f"{self.major}.{self.minor}.{self.patch}"
        if self.prerelease:
            base += f"-{self.prerelease}"
        return base

    def tag(self) -> str:
        return f"v{self}"


@dataclass
class ConventionalCommit:
    """A parsed conventional commit."""
    hash: str
    type: str           # feat, fix, chore, docs, etc.
    scope: str = ""     # optional scope
    description: str = ""
    body: str = ""
    breaking: bool = False
    breaking_description: str = ""
    raw_message: str = ""
    author: str = ""
    date: str = ""

    @property
    def bump_type(self) -> str:
        """Determine what kind of version bump this commit warrants."""
        if self.breaking:
            return "major"
        elif self.type == "feat":
            return "minor"
        elif self.type in ("fix", "perf"):
            return "patch"
        else:
            return "none"


@dataclass
class VersionResult:
    """Result of version calculation."""
    current: SemVer
    next: SemVer
    bump_type: str  # major, minor, patch, none
    commits: list[ConventionalCommit] = field(default_factory=list)
    non_conventional: list[str] = field(default_factory=list)

    @property
    def has_bump(self) -> bool:
        return self.bump_type != "none"


# ── Git operations ───────────────────────────────────────────────────────────

def git_run(*args: str, cwd: str | None = None) -> str:
    """Run a git command and return stdout."""
    try:
        result = subprocess.run(
            ["git"] + list(args),
            capture_output=True, text=True,
            cwd=cwd, timeout=30,
        )
        return result.stdout.strip()
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return ""


def get_latest_tag(cwd: str | None = None) -> str | None:
    """Get the latest semver tag."""
    # Try to get latest tag reachable from HEAD
    tags = git_run("tag", "--list", "--sort=-version:refname",
                   "v*.*.*", cwd=cwd)
    if not tags:
        # Also try without v prefix
        tags = git_run("tag", "--list", "--sort=-version:refname",
                       "*.*.*", cwd=cwd)
    if tags:
        for tag in tags.splitlines():
            tag = tag.strip()
            if re.match(r'^v?\d+\.\d+\.\d+', tag):
                return tag
    return None


def get_commits_since(ref: str | None, cwd: str | None = None) -> list[str]:
    """Get commit messages since a ref (or all if None)."""
    # Use END_ENTRY marker to handle multiline bodies
    sep = "---END_ENTRY---"
    fmt = f"%H|||%s|||%b|||%an|||%ai{sep}"
    if ref:
        output = git_run("log", f"{ref}..HEAD", f"--format={fmt}",
                         "--no-merges", cwd=cwd)
    else:
        output = git_run("log", f"--format={fmt}", "--no-merges", cwd=cwd)

    if not output:
        return []
    # Split on our marker, filter empties
    entries = [e.strip() for e in output.split(sep) if e.strip()]
    return entries


# ── Conventional commit parsing ──────────────────────────────────────────────

# Pattern: type(scope)!: description
CC_PATTERN = re.compile(
    r'^(?P<type>[a-z]+)'           # type (feat, fix, etc.)
    r'(?:\((?P<scope>[^)]+)\))?'   # optional (scope)
    r'(?P<bang>!)?'                 # optional ! for breaking
    r':\s*'                        # colon + space
    r'(?P<desc>.+)$'               # description
)

VALID_TYPES = {
    "feat", "fix", "docs", "style", "refactor", "perf", "test",
    "build", "ci", "chore", "revert",
}


def parse_commit(raw: str) -> ConventionalCommit | None:
    """Parse a raw git log entry into a ConventionalCommit."""
    parts = raw.split("|||", 4)  # Split into max 5 parts
    if len(parts) < 5:
        return None

    hash_val = parts[0].strip()
    subject = parts[1].strip()
    # Body may contain newlines — everything between subject and author
    body_and_rest = parts[2]
    # Author and date are at the end, after the last |||
    author = parts[3].strip()
    date = parts[4].strip()
    body = body_and_rest.strip()

    m = CC_PATTERN.match(subject)
    if not m:
        return None

    commit_type = m.group("type")
    scope = m.group("scope") or ""
    bang = m.group("bang")
    desc = m.group("desc").strip()

    # Check for valid type
    if commit_type not in VALID_TYPES:
        return None

    # Check for breaking change
    breaking = bool(bang)
    breaking_desc = ""

    if body:
        # Look for BREAKING CHANGE: or BREAKING-CHANGE: in body/footer
        for line in body.splitlines():
            line = line.strip()
            if line.startswith("BREAKING CHANGE:") or line.startswith("BREAKING-CHANGE:"):
                breaking = True
                breaking_desc = line.split(":", 1)[1].strip()
                break

    return ConventionalCommit(
        hash=hash_val,
        type=commit_type,
        scope=scope,
        description=desc,
        body=body,
        breaking=breaking,
        breaking_description=breaking_desc,
        raw_message=subject,
        author=author,
        date=date,
    )


# ── Version calculation ──────────────────────────────────────────────────────

def calculate_next_version(
    cwd: str | None = None,
    from_ref: str | None = None,
    zero_major: bool = True,
) -> VersionResult:
    """Calculate the next version from git history."""

    # Get current version from latest tag
    if from_ref:
        current_tag = from_ref
    else:
        current_tag = get_latest_tag(cwd)

    if current_tag:
        current = SemVer.parse(current_tag)
    else:
        current = SemVer(0, 0, 0)
        current_tag = None

    # Get commits since last tag
    raw_commits = get_commits_since(current_tag, cwd)

    commits: list[ConventionalCommit] = []
    non_conventional: list[str] = []

    for raw in raw_commits:
        if not raw.strip():
            continue
        commit = parse_commit(raw)
        if commit:
            commits.append(commit)
        else:
            # Extract just the subject for non-conventional
            parts = raw.split("|||")
            if len(parts) >= 2:
                non_conventional.append(parts[1].strip())

    # Determine bump type (highest wins)
    bump_type = "none"
    for commit in commits:
        cb = commit.bump_type
        if cb == "major":
            bump_type = "major"
            break  # Can't go higher
        elif cb == "minor" and bump_type != "major":
            bump_type = "minor"
        elif cb == "patch" and bump_type == "none":
            bump_type = "patch"

    # Apply zero-major rule: in 0.x.y, breaking changes bump minor, not major
    if zero_major and current.major == 0 and bump_type == "major":
        bump_type = "minor"

    # Calculate next version
    if bump_type == "major":
        next_ver = current.bump_major()
    elif bump_type == "minor":
        next_ver = current.bump_minor()
    elif bump_type == "patch":
        next_ver = current.bump_patch()
    else:
        next_ver = current  # No bump needed

    return VersionResult(
        current=current,
        next=next_ver,
        bump_type=bump_type,
        commits=commits,
        non_conventional=non_conventional,
    )


# ── Changelog generation ────────────────────────────────────────────────────

def generate_changelog(result: VersionResult) -> str:
    """Generate a markdown changelog from commits."""
    lines = []
    today = datetime.now().strftime("%Y-%m-%d")

    lines.append(f"## {result.next.tag()} ({today})")
    lines.append("")

    # Group commits by type
    groups: dict[str, list[ConventionalCommit]] = {}
    for commit in result.commits:
        groups.setdefault(commit.type, []).append(commit)

    # Render groups in order
    type_labels = {
        "feat": "🚀 Features",
        "fix": "🐛 Bug Fixes",
        "perf": "⚡ Performance",
        "docs": "📖 Documentation",
        "refactor": "♻️ Refactoring",
        "test": "🧪 Tests",
        "build": "📦 Build",
        "ci": "⚙️ CI",
        "chore": "🔧 Chores",
        "style": "🎨 Style",
        "revert": "⏪ Reverts",
    }

    # Breaking changes first
    breaking = [c for c in result.commits if c.breaking]
    if breaking:
        lines.append("### ⚠️ Breaking Changes")
        lines.append("")
        for c in breaking:
            scope = f"**{c.scope}:** " if c.scope else ""
            desc = c.breaking_description or c.description
            lines.append(f"- {scope}{desc} ({c.hash[:8]})")
        lines.append("")

    # Then by type
    type_order = ["feat", "fix", "perf", "docs", "refactor",
                  "test", "build", "ci", "chore", "style", "revert"]

    for t in type_order:
        if t not in groups:
            continue
        commits = groups[t]
        label = type_labels.get(t, t.title())
        lines.append(f"### {label}")
        lines.append("")
        for c in commits:
            scope = f"**{c.scope}:** " if c.scope else ""
            lines.append(f"- {scope}{c.description} ({c.hash[:8]})")
        lines.append("")

    # Non-conventional commits (if any)
    if result.non_conventional:
        lines.append("### Other")
        lines.append("")
        for msg in result.non_conventional[:10]:
            lines.append(f"- {msg}")
        lines.append("")

    return "\n".join(lines)


# ── Version file updaters ────────────────────────────────────────────────────

def update_pyproject_toml(new_version: str, cwd: str = ".") -> bool:
    """Update version in pyproject.toml."""
    path = Path(cwd) / "pyproject.toml"
    if not path.exists():
        return False

    content = path.read_text(encoding="utf-8")
    new_content = re.sub(
        r'^(version\s*=\s*)"[^"]*"',
        rf'\g<1>"{new_version}"',
        content,
        count=1,
        flags=re.MULTILINE,
    )

    if new_content == content:
        # Try single quotes
        new_content = re.sub(
            r"^(version\s*=\s*)'[^']*'",
            rf"\g<1>'{new_version}'",
            content,
            count=1,
            flags=re.MULTILINE,
        )

    if new_content != content:
        path.write_text(new_content, encoding="utf-8")
        return True
    return False


def update_init_version(new_version: str, cwd: str = ".") -> bool:
    """Update __version__ in __init__.py or main module."""
    for pattern in ["*/__init__.py", "*.py"]:
        import glob
        for filepath in sorted(glob.glob(str(Path(cwd) / pattern))):
            path = Path(filepath)
            if path.name.startswith("test_"):
                continue
            try:
                content = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue

            new_content = re.sub(
                r'^(__version__\s*=\s*)"[^"]*"',
                rf'\g<1>"{new_version}"',
                content,
                count=1,
                flags=re.MULTILINE,
            )
            if new_content == content:
                new_content = re.sub(
                    r"^(__version__\s*=\s*)'[^']*'",
                    rf"\g<1>'{new_version}'",
                    content,
                    count=1,
                    flags=re.MULTILINE,
                )

            if new_content != content:
                path.write_text(new_content, encoding="utf-8")
                return True
    return False


# ── Output formatting ────────────────────────────────────────────────────────

GREEN = "\033[92m"
YELLOW = "\033[93m"
RED = "\033[91m"
GRAY = "\033[90m"
BOLD = "\033[1m"
RESET = "\033[0m"

BUMP_COLORS = {
    "major": RED,
    "minor": YELLOW,
    "patch": GREEN,
    "none": GRAY,
}


def format_text(result: VersionResult, verbose: bool = False) -> str:
    """Format result as terminal text."""
    lines = []
    lines.append("")
    lines.append(f"  nextver — Semantic Version Calculator")
    lines.append(f"  {'─' * 42}")

    color = BUMP_COLORS.get(result.bump_type, "")
    lines.append(f"  Current: {BOLD}{result.current}{RESET}")

    if result.has_bump:
        lines.append(f"  Next:    {BOLD}{color}{result.next}{RESET} "
                     f"({result.bump_type} bump)")
    else:
        lines.append(f"  Next:    {GRAY}no bump needed{RESET}")

    lines.append(f"  Commits: {len(result.commits)} conventional, "
                 f"{len(result.non_conventional)} other")
    lines.append("")

    if verbose and result.commits:
        # Group by type
        type_counts: dict[str, int] = {}
        for c in result.commits:
            type_counts[c.type] = type_counts.get(c.type, 0) + 1

        lines.append(f"  Commit breakdown:")
        for t, count in sorted(type_counts.items(), key=lambda x: -x[1]):
            lines.append(f"    {t}: {count}")
        lines.append("")

        # Show breaking changes
        breaking = [c for c in result.commits if c.breaking]
        if breaking:
            lines.append(f"  ⚠️  Breaking changes:")
            for c in breaking:
                desc = c.breaking_description or c.description
                lines.append(f"    - {desc} ({c.hash[:8]})")
            lines.append("")

        # Show recent commits
        lines.append(f"  Recent commits:")
        for c in result.commits[:10]:
            icon = "🔴" if c.breaking else "🟢" if c.type == "feat" else "🔵" if c.type == "fix" else "⚪"
            scope = f"({c.scope}) " if c.scope else ""
            lines.append(f"    {icon} {c.type}{scope}: {c.description}")
        if len(result.commits) > 10:
            lines.append(f"    ... and {len(result.commits) - 10} more")
        lines.append("")

    return "\n".join(lines)


def format_json(result: VersionResult) -> str:
    """Format result as JSON."""
    data = {
        "current_version": str(result.current),
        "next_version": str(result.next),
        "bump_type": result.bump_type,
        "has_bump": result.has_bump,
        "commit_count": len(result.commits),
        "non_conventional_count": len(result.non_conventional),
        "commits": [
            {
                "hash": c.hash,
                "type": c.type,
                "scope": c.scope,
                "description": c.description,
                "breaking": c.breaking,
                "bump": c.bump_type,
            }
            for c in result.commits
        ],
    }
    return json.dumps(data, indent=2)


# ── CLI ──────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        prog="nextver",
        description="Automatic semantic version calculator from conventional commits",
    )
    parser.add_argument("path", nargs="?", default=".",
                        help="Git repository path (default: .)")
    parser.add_argument("--from", "-f", dest="from_ref", metavar="REF",
                        help="Override base version/tag")
    parser.add_argument("--changelog", "-c", action="store_true",
                        help="Generate changelog")
    parser.add_argument("--apply", "-a", action="store_true",
                        help="Apply: update pyproject.toml, create tag")
    parser.add_argument("--dry-run", "-n", action="store_true",
                        help="Show what --apply would do without doing it")
    parser.add_argument("--no-zero-major", action="store_true",
                        help="Don't treat 0.x.y specially (breaking = major even in 0.x)")
    parser.add_argument("--json", "-j", action="store_true",
                        help="JSON output")
    parser.add_argument("--verbose", "-v", action="store_true",
                        help="Show detailed commit breakdown")
    parser.add_argument("--quiet", "-q", action="store_true",
                        help="Only print the next version number")
    parser.add_argument("--version", "-V", action="version",
                        version=f"nextver {VERSION}")

    args = parser.parse_args()

    # Check if we're in a git repo
    if not (Path(args.path) / ".git").exists():
        top = git_run("rev-parse", "--show-toplevel", cwd=args.path)
        if not top:
            print("Error: not in a git repository", file=sys.stderr)
            sys.exit(1)

    result = calculate_next_version(
        cwd=args.path,
        from_ref=args.from_ref,
        zero_major=not args.no_zero_major,
    )

    # Quiet mode — just print the version
    if args.quiet:
        if result.has_bump:
            print(result.next)
        else:
            print(result.current)
        sys.exit(0)

    # Changelog mode
    if args.changelog:
        if result.commits:
            print(generate_changelog(result))
        else:
            print("No conventional commits found — no changelog to generate.",
                  file=sys.stderr)
        sys.exit(0)

    # Apply mode
    if args.apply or args.dry_run:
        if not result.has_bump:
            print("No version bump needed — no changes to apply.",
                  file=sys.stderr)
            sys.exit(0)

        new_ver = str(result.next)
        new_tag = result.next.tag()

        if args.dry_run:
            print(f"  Would bump: {result.current} → {result.next} ({result.bump_type})")
            print(f"  Would update: pyproject.toml version to \"{new_ver}\"")
            print(f"  Would create tag: {new_tag}")
            sys.exit(0)

        # Actually apply
        updated_pyproject = update_pyproject_toml(new_ver, args.path)
        updated_init = update_init_version(new_ver, args.path)

        if updated_pyproject:
            print(f"  ✅ Updated pyproject.toml → {new_ver}")
        if updated_init:
            print(f"  ✅ Updated __version__ → {new_ver}")

        if updated_pyproject or updated_init:
            # Stage and commit
            git_run("add", "-A", cwd=args.path)
            git_run("commit", "-m", f"chore: bump version to {new_ver}",
                    cwd=args.path)
            print(f"  ✅ Committed version bump")

        # Create tag
        git_run("tag", "-a", new_tag, "-m", f"Release {new_ver}",
                cwd=args.path)
        print(f"  ✅ Created tag {new_tag}")
        print(f"\n  Run 'git push && git push --tags' to publish.")
        sys.exit(0)

    # Default: show result
    if args.json:
        print(format_json(result))
    else:
        print(format_text(result, verbose=args.verbose))

    sys.exit(0)


if __name__ == "__main__":
    main()
