# Developing AppDevCommons

## Setup

1. **Clone and create a virtual environment:**
   ```bash
   git clone https://github.com/sl5234/AppDevCommons.git
   cd AppDevCommons
   python3 -m venv venv
   source venv/bin/activate
   ```

2. **Install development dependencies:**
   ```bash
   pip install -e ".[dev]"
   ```

3. **Run tests:**
   ```bash
   pytest
   ```

4. **Format code:**
   ```bash
   black src/ tests/
   ```

5. **Lint code:**
   ```bash
   ruff check src/ tests/
   ```

6. **Type checking:**
   ```bash
   mypy src/
   ```

## Claude Code settings

This repository's `.claude/settings.json` turns on Claude Code's sandbox and denies
reading `logs/sensitive/`, as described in the README's
[Keeping sensitive logs away from Claude Code](README.md#keeping-sensitive-logs-away-from-claude-code).
Network access from sandboxed commands is allowed to GitHub and PyPI; other hosts
prompt for approval.

## Building and Distributing

To build the package:

```bash
# Clean previous builds (important to avoid uploading old versions)
rm -rf dist/ build/
find . -type d -name "*.egg-info" -exec rm -rf {} + 2>/dev/null || true

# Build the package
python -m build
```

To upload to PyPI (after configuring credentials):

```bash
twine upload dist/*
```

## Project Structure

```
AppDevCommons/
├── src/
│   └── appdevcommons/
│       ├── __init__.py
│       ├── hash_generator.py
│       ├── kms_encryptor.py
│       ├── logger.py
│       ├── unique_id.py
│       └── services/
├── tests/
│   └── test_*.py
├── .claude/settings.json
├── pyproject.toml
├── requirements.txt
├── requirements-dev.txt
├── README.md
├── DEVELOPMENT.md
└── LICENSE
```
