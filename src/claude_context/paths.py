"""Centralised path resolution for ClaudeContext.

Every path constant and OS-detection helper lives here so server.py and
setup_machine.py stay in sync.
"""

from __future__ import annotations

import os
import platform
import subprocess
from pathlib import Path
from typing import Optional


# ── OS detection ─────────────────────────────────────────────────────────────

def detect_wsl() -> bool:
    try:
        return "microsoft" in Path("/proc/version").read_text().lower()
    except Exception:
        return False


IS_WSL = detect_wsl()
IS_WINDOWS = platform.system() == "Windows"


# ── Core directories ────────────────────────────────────────────────────────

CLAUDE_DIR          = Path.home() / ".claude"
PROJECTS_DIR        = CLAUDE_DIR / "projects"
CAPABILITIES_DIR    = CLAUDE_DIR / "capabilities"
HOOKS_DIR           = CLAUDE_DIR / "hooks"
SCHEDULED_TASKS_DIR = CLAUDE_DIR / "scheduled-tasks"

GLOBAL_MEMORY       = CLAUDE_DIR / "CLAUDE.md"
MCP_MANIFEST        = CAPABILITIES_DIR / "mcp_servers.json"
LOCAL_MAP_FILE      = CLAUDE_DIR / "project_map.json"
SHARED_MAP_FILE     = CLAUDE_DIR / "shared_project_map.json"
MCP_CONFIG_FILE     = CLAUDE_DIR / "mcp_config.json"
STIGNORE_FILE       = CLAUDE_DIR / ".stignore"


# ── claude.json resolution ──────────────────────────────────────────────────

_CLAUDE_JSON_CANDIDATES = [
    Path.home() / ".claude.json",                           # root home (this machine)
    CLAUDE_DIR / "claude.json",                              # inside .claude/
    Path.home() / ".config" / "claude" / "claude.json",      # XDG-style
]


def find_claude_json() -> Path:
    """Return the first existing claude.json, or the default location."""
    for p in _CLAUDE_JSON_CANDIDATES:
        if p.exists():
            return p
    return _CLAUDE_JSON_CANDIDATES[0]


CLAUDE_JSON_CANDIDATES = _CLAUDE_JSON_CANDIDATES


# ── Desktop app config ──────────────────────────────────────────────────────

def desktop_config_paths() -> list[Path]:
    """Paths to claude_desktop_config.json for each supported platform."""
    paths: list[Path] = []
    system = platform.system()
    if system == "Darwin":
        paths.append(
            Path.home() / "Library" / "Application Support" / "Claude"
            / "claude_desktop_config.json"
        )
    elif system == "Windows":
        appdata = os.environ.get("APPDATA", "")
        if appdata:
            paths.append(Path(appdata) / "Claude" / "claude_desktop_config.json")
    elif IS_WSL:
        try:
            r = subprocess.run(
                ["cmd.exe", "/c", "echo %APPDATA%"],
                capture_output=True, text=True, timeout=5,
            )
            wsl_r = subprocess.run(
                ["wslpath", "-u", r.stdout.strip()],
                capture_output=True, text=True, timeout=3,
            )
            if wsl_r.returncode == 0:
                paths.append(
                    Path(wsl_r.stdout.strip()) / "Claude"
                    / "claude_desktop_config.json"
                )
        except Exception:
            pass
    # Fallback for Linux native
    paths.append(Path.home() / ".config" / "Claude" / "claude_desktop_config.json")
    return paths


# ── Default scan dirs ───────────────────────────────────────────────────────

DEFAULT_SCAN_DIRS = [
    Path.home() / "code",
    Path.home() / "projects",
    Path.home() / "src",
    Path.home() / "repos",
    Path.home() / "work",
    Path.home(),
]


# ── Syncthing .stignore ────────────────────────────────────────────────────

STIGNORE_CONTENT = """\
// Machine-specific — never sync these
project_map.json
mcp_config.json
claude.json

// Session / cache data
sessions
session-env
tasks
file-history
todos
debug
telemetry
paste-cache
shell-snapshots
stats-cache.json
statsig
cache
history.jsonl
*.jsonl
.credentials.json
security_warnings_state_*.json
mcp-needs-auth-cache.json
backups

// Plugin cache (re-download on each machine)
plugins/cache
plugins/data

// Syncthing housekeeping
.stversions
"""
