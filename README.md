# nextver

**Automatic semantic version calculator** — zero-dependency CLI that reads your git log, parses [conventional commits](https://www.conventionalcommits.org/), and tells you what the next version should be.

## Why?

- `python-semantic-release` needs **13 dependencies** (click, gitpython, requests, pydantic, jinja2, etc.)
- `commitizen` needs **8+ dependencies**
- `semantic-release` (Node) needs the entire Node.js ecosystem
- `semverbump` on PyPI only does manual bumps — no git history analysis

nextver does the same core job with **zero dependencies**.

## Installation

```bash
# Just run it
python nextver.py

# Or install
pip install .
nextver
```

## Usage

```bash
# What's my next version?
nextver
# → Current: 0.1.0
# → Next:    0.2.0 (minor bump)

# Just the version number (for scripts)
nextver --quiet
# → 0.2.0

# Generate changelog
nextver --changelog

# See what would happen
nextver --dry-run

# Actually bump version + create tag
nextver --apply

# Detailed commit breakdown
nextver --verbose

# JSON output
nextver --json

# Override base version
nextver --from v1.0.0
```

## How It Works

1. Finds the latest semver tag (`v*.*.*`)
2. Reads all commits since that tag
3. Parses [conventional commits](https://www.conventionalcommits.org/) (`feat:`, `fix:`, `feat!:`, `BREAKING CHANGE:`, etc.)
4. Determines the bump type:
   - `BREAKING CHANGE` or `!` → **major** bump
   - `feat:` → **minor** bump
   - `fix:` or `perf:` → **patch** bump
   - Everything else → no bump
5. Calculates the next version

### Zero-Major Rule

By default, when your version is `0.x.y` (pre-1.0), breaking changes bump **minor** instead of major. This follows semver convention for initial development. Use `--no-zero-major` to disable this.

## Conventional Commits

nextver understands the full [conventional commits](https://www.conventionalcommits.org/) spec:

```
feat: add user authentication         → minor bump
fix: handle null in parser             → patch bump
feat!: redesign config format          → major bump
feat(api): add REST endpoints          → minor bump (with scope)
docs: update README                    → no bump
chore: update dependencies             → no bump

# Multi-line with footer:
feat: add streaming support

BREAKING CHANGE: Response format changed from JSON to NDJSON
```

Supported types: `feat`, `fix`, `docs`, `style`, `refactor`, `perf`, `test`, `build`, `ci`, `chore`, `revert`

## Changelog Generation

```bash
nextver --changelog
```

Output:
```markdown
## v0.2.0 (2026-02-03)

### ⚠️ Breaking Changes

- Config file format changed from YAML to TOML (9cf7480b)

### 🚀 Features

- **auth:** add JWT authentication (c04d76a3)

### 🐛 Bug Fixes

- **db:** connection pool leak on timeout (50ef5c9b)
- handle null pointer in parser (f26d00df)

### 📖 Documentation

- update API documentation (11f3b958)
```

## Apply Mode

```bash
# Preview changes
nextver --dry-run
# → Would bump: 0.1.0 → 0.2.0 (minor)
# → Would update: pyproject.toml version to "0.2.0"
# → Would create tag: v0.2.0

# Apply changes
nextver --apply
# → ✅ Updated pyproject.toml → 0.2.0
# → ✅ Committed version bump
# → ✅ Created tag v0.2.0
```

`--apply` will:
1. Update `version` in `pyproject.toml`
2. Update `__version__` in Python files (if found)
3. Commit the changes
4. Create an annotated git tag

## CI Integration

```yaml
# GitHub Actions — check if version needs bumping
- name: Check version
  run: |
    NEXT=$(python nextver.py --quiet)
    echo "Next version: $NEXT"

# Auto-release
- name: Release
  run: |
    python nextver.py --apply
    git push && git push --tags
```

```bash
# In scripts
VERSION=$(nextver --quiet)
echo "Building version $VERSION"
```

## JSON Output

```bash
nextver --json | jq '{current: .current_version, next: .next_version, bump: .bump_type}'
```

## Requirements

- Python 3.9+
- Git (for reading history)
- Zero Python dependencies (stdlib only)

## License

MIT
