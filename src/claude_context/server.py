"""
ClaudeContext MCP server — unified capability mirror for Claude Code.

Keeps every Claude install on every machine identical to your laptop:
  MCPs, skills, scheduled tasks, hooks, project memory, global memory

Tools
-----
  memory_read              read global or project CLAUDE.md
  memory_write             smart-merge content into a CLAUDE.md
  memory_list_projects     list ~/.claude/projects/ with git remote names
  memory_sync_status       Syncthing health + role + drift report
  memory_register          bind a project hash to a local path
  memory_config            view/update this machine's local config
  capabilities_export      (master) snapshot current MCPs into mcp_servers.json
  capabilities_apply       (any)   regenerate claude.json from mcp_servers.json
  capabilities_status      diff what's installed vs what's in the manifest
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import hashlib
import base64
import urllib.request
from pathlib import Path
from datetime import datetime
from typing import Optional

from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, Field, ConfigDict

from claude_context.paths import (
    CLAUDE_DIR, PROJECTS_DIR, CAPABILITIES_DIR,
    GLOBAL_MEMORY, MCP_MANIFEST, LOCAL_MAP_FILE, SHARED_MAP_FILE,
    MCP_CONFIG_FILE, DEFAULT_SCAN_DIRS,
    find_claude_json, desktop_config_paths, detect_wsl,
)


# ── Server ────────────────────────────────────────────────────────────────────

mcp = FastMCP("claude_context")


# ── Machine config ────────────────────────────────────────────────────────────

import platform as _platform


def _default_config() -> dict:
    return {
        "role":         "replica",
        "machine_name": socket.gethostname(),
        "os_type":      _platform.system().lower(),
        "scan_dirs":    [str(d) for d in DEFAULT_SCAN_DIRS if d.exists()],
        "is_wsl":       detect_wsl(),
    }


def _load_config() -> dict:
    if MCP_CONFIG_FILE.exists():
        try:
            saved = json.loads(MCP_CONFIG_FILE.read_text())
            base = _default_config()
            base.update(saved)
            return base
        except Exception:
            pass
    return _default_config()


def _save_config(cfg: dict) -> None:
    CLAUDE_DIR.mkdir(exist_ok=True)
    MCP_CONFIG_FILE.write_text(json.dumps(cfg, indent=2))


def _is_master() -> bool:
    return _load_config().get("role") == "master"


def _scan_dirs() -> list[Path]:
    return [Path(d) for d in _load_config().get("scan_dirs", []) if Path(d).exists()]


# ── Filesystem helpers ────────────────────────────────────────────────────────

def _ensure_dirs() -> None:
    for d in [CLAUDE_DIR, PROJECTS_DIR, CAPABILITIES_DIR]:
        d.mkdir(parents=True, exist_ok=True)


def _read_file(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.exists() else ""


def _project_path(h: str) -> Path:
    return PROJECTS_DIR / h / "CLAUDE.md"


# ── Project map ───────────────────────────────────────────────────────────────

def _load_local_map() -> dict[str, dict]:
    try:
        return json.loads(LOCAL_MAP_FILE.read_text()) if LOCAL_MAP_FILE.exists() else {}
    except Exception:
        return {}


def _load_shared_map() -> dict[str, dict]:
    try:
        return json.loads(SHARED_MAP_FILE.read_text()) if SHARED_MAP_FILE.exists() else {}
    except Exception:
        return {}


def _merged_map() -> dict[str, dict]:
    combined = _load_shared_map()
    combined.update(_load_local_map())
    return combined


def _save_local_map(m: dict) -> None:
    LOCAL_MAP_FILE.write_text(json.dumps(m, indent=2))


def _save_shared_map(m: dict) -> None:
    SHARED_MAP_FILE.write_text(json.dumps(m, indent=2))


# ── Git / hash helpers ────────────────────────────────────────────────────────

def _git_remote(path: Path) -> Optional[str]:
    try:
        r = subprocess.run(
            ["git", "-C", str(path), "remote", "get-url", "origin"],
            capture_output=True, text=True, timeout=5,
        )
        return r.stdout.strip() if r.returncode == 0 else None
    except Exception:
        return None


def _compute_hashes(path: Path) -> list[str]:
    s = str(path)
    d = hashlib.sha256(s.encode()).digest()
    return [
        s.replace("/", "-"),
        hashlib.sha256(s.encode()).hexdigest(),
        hashlib.md5(s.encode()).hexdigest(),
        base64.urlsafe_b64encode(d).rstrip(b"=").decode(),
    ]


# ── Project discovery ─────────────────────────────────────────────────────────

def _discover_projects() -> dict[str, dict]:
    _ensure_dirs()
    if not PROJECTS_DIR.exists():
        return {}
    existing = {p.name for p in PROJECTS_DIR.iterdir() if p.is_dir()}
    local = _load_local_map()
    shared = _load_shared_map()
    shared_dirty = False
    for root in _scan_dirs():
        try:
            for entry in root.rglob(".git"):
                repo = entry.parent
                if len(repo.relative_to(root).parts) > 3:
                    continue
                remote = _git_remote(repo) or str(repo)
                for candidate in _compute_hashes(repo):
                    if candidate not in existing:
                        continue
                    if candidate not in local:
                        local[candidate] = {"path": str(repo), "remote": remote}
                    if _is_master() and candidate not in shared:
                        shared[candidate] = {"remote": remote}
                        shared_dirty = True
        except PermissionError:
            continue
    _save_local_map(local)
    if _is_master() and shared_dirty:
        _save_shared_map(shared)
    return _merged_map()


# ── Smart merge ───────────────────────────────────────────────────────────────

def _parse_sections(text: str) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {"__preamble__": []}
    current = "__preamble__"
    for line in text.splitlines():
        if line.startswith("## "):
            current = line[3:].strip()
            sections.setdefault(current, [])
        else:
            sections[current].append(line)
    return sections


def _render_sections(sections: dict[str, list[str]]) -> str:
    parts: list[str] = []
    for heading, lines in sections.items():
        if heading != "__preamble__":
            parts.append(f"## {heading}")
        parts.extend(lines)
    return "\n".join(parts).strip() + "\n"


def _normalise(line: str) -> str:
    return re.sub(r"[^\w\s]", "", line.lower()).strip()


def _dedupe(existing: list[str], incoming: list[str]) -> list[str]:
    seen = {_normalise(l) for l in existing if l.strip()}
    result = list(existing)
    for line in incoming:
        if line.strip() and _normalise(line) not in seen:
            result.append(line)
            seen.add(_normalise(line))
    return result


def _smart_merge(original: str, new_content: str) -> str:
    orig = _parse_sections(original)
    news = _parse_sections(new_content)
    merged = dict(orig)
    for heading, new_lines in news.items():
        if heading in merged:
            while merged[heading] and not merged[heading][-1].strip():
                merged[heading].pop()
            merged[heading] = _dedupe(merged[heading], new_lines)
        else:
            merged[heading] = new_lines
    return _render_sections(merged)


# ── MCP manifest helpers ──────────────────────────────────────────────────────

def _load_manifest() -> dict:
    if MCP_MANIFEST.exists():
        try:
            return json.loads(MCP_MANIFEST.read_text())
        except Exception:
            pass
    return {"servers": {}, "version": 1}


def _save_manifest(manifest: dict) -> None:
    CAPABILITIES_DIR.mkdir(parents=True, exist_ok=True)
    MCP_MANIFEST.write_text(json.dumps(manifest, indent=2))


def _resolve_server_entry(name: str, defn: dict) -> Optional[dict]:
    """Convert a portable mcp_servers.json definition into a concrete
    mcpServers entry for claude.json / claude_desktop_config.json."""
    kind = defn.get("type", "")
    env = defn.get("env", {})

    if kind == "python_script":
        base = Path(defn.get("base_dir", "~")).expanduser()
        script = base / defn["script"]
        if not script.exists():
            return None
        python = shutil.which("python3") or shutil.which("python") or "python3"
        return {
            "command": python,
            "args": [str(script)] + defn.get("args", []),
            "env": env,
        }

    if kind == "npm":
        npx = shutil.which("npx")
        if not npx:
            return None
        return {
            "command": npx,
            "args": ["-y", defn["package"]] + defn.get("args", []),
            "env": env,
        }

    if kind == "binary":
        cmd = shutil.which(defn.get("command", ""))
        if not cmd:
            return None
        return {
            "command": cmd,
            "args": defn.get("args", []),
            "env": env,
        }

    if kind == "remote":
        return {"url": defn["url"]}

    return None


def _write_mcp_configs(mcp_entries: dict, remote_entries: list) -> list[str]:
    """Write resolved MCP entries to both claude.json and claude_desktop_config.json."""
    written = []

    def _merge_into(cfg_path: Path) -> None:
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            data = json.loads(cfg_path.read_text()) if cfg_path.exists() else {}
        except Exception:
            data = {}
        data["mcpServers"] = mcp_entries
        if remote_entries:
            data["remoteServers"] = remote_entries
        cfg_path.write_text(json.dumps(data, indent=2))
        written.append(str(cfg_path))

    _merge_into(find_claude_json())

    for desktop in desktop_config_paths():
        if desktop.exists():
            _merge_into(desktop)
            break

    return written


# ── Syncthing helpers ─────────────────────────────────────────────────────────

def _syncthing_key() -> Optional[str]:
    for p in [
        Path.home() / ".config/syncthing/config.xml",
        Path.home() / "Library/Application Support/Syncthing/config.xml",
        Path("/var/lib/syncthing/.config/syncthing/config.xml"),
    ]:
        if p.exists():
            m = re.search(r"<apikey>([^<]+)</apikey>", p.read_text())
            if m:
                return m.group(1)
    return None


def _st_get(endpoint: str, key: Optional[str]) -> Optional[dict]:
    try:
        req = urllib.request.Request(
            f"http://localhost:8384{endpoint}",
            headers={"X-API-Key": key or ""},
        )
        with urllib.request.urlopen(req, timeout=4) as r:
            return json.loads(r.read())
    except Exception:
        return None


# ── Project resolver ──────────────────────────────────────────────────────────

def _resolve_project(identifier: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    if identifier is None:
        return None, None
    _ensure_dirs()
    if (PROJECTS_DIR / identifier).is_dir():
        return identifier, None
    id_low = identifier.lower()
    for h, info in _merged_map().items():
        if id_low in (info.get("remote") or "").lower() \
                or id_low in (info.get("path") or "").lower():
            return h, None
    return None, (
        f"Project '{identifier}' not found. "
        "Run memory_list_projects() to see available projects."
    )


# ── Pydantic input models ─────────────────────────────────────────────────────

class ReadInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    project: Optional[str] = Field(
        default=None,
        description="Project hash or git-remote substring. Omit for global CLAUDE.md.",
    )


class WriteInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    content: str = Field(..., min_length=1,
        description="Markdown to merge. Use '## Section' headers to target sections.")
    project: Optional[str] = Field(default=None, description="Target project (default: global).")
    dry_run: bool = Field(default=False, description="Preview without writing.")


class RegisterInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    path: str = Field(..., min_length=1, description="Absolute path to a local git project.")


class ConfigInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    role: Optional[str] = Field(default=None, description="'master' or 'replica'.")
    machine_name: Optional[str] = Field(default=None, description="Friendly machine label.")
    scan_dirs: Optional[list[str]] = Field(default=None, description="Dirs to scan for git repos.")


class ExportInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    include_env_keys: bool = Field(
        default=True,
        description="Include env var key names (not values) so replicas know what vars to set.",
    )


class ApplyInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    dry_run: bool = Field(
        default=False,
        description="Show what would be written without writing anything.",
    )


# ── Memory tools ──────────────────────────────────────────────────────────────

@mcp.tool(name="memory_read",
          annotations={"title": "Read Claude memory", "readOnlyHint": True,
                        "destructiveHint": False, "idempotentHint": True, "openWorldHint": False})
async def memory_read(params: ReadInput) -> str:
    """Read the contents of a CLAUDE.md memory file."""
    _ensure_dirs()
    h, err = _resolve_project(params.project)
    if err:
        return f"Error: {err}"
    if h is None:
        content, label = _read_file(GLOBAL_MEMORY), "Global (~/.claude/CLAUDE.md)"
    else:
        content = _read_file(_project_path(h))
        label = _merged_map().get(h, {}).get("remote") or h
    return f"[{label}] — empty.\n" if not content.strip() else f"# {label}\n\n{content}"


@mcp.tool(name="memory_write",
          annotations={"title": "Write (smart-merge) Claude memory", "readOnlyHint": False,
                        "destructiveHint": False, "idempotentHint": False, "openWorldHint": False})
async def memory_write(params: WriteInput) -> str:
    """Smart-merge new content into a CLAUDE.md memory file.
    Section-aware and idempotent — re-running the same content adds nothing."""
    _ensure_dirs()
    h, err = _resolve_project(params.project)
    if err:
        return f"Error: {err}"

    cfg = _load_config()
    role_pfx = "" if cfg.get("role") == "master" else f"[REPLICA:{cfg.get('machine_name')}] "

    if h is None:
        target, label = GLOBAL_MEMORY, f"{role_pfx}Global (~/.claude/CLAUDE.md)"
    else:
        target = _project_path(h)
        target.parent.mkdir(parents=True, exist_ok=True)
        label = f"{role_pfx}{_merged_map().get(h, {}).get('remote') or h}"

    original = _read_file(target)
    merged = _smart_merge(original, params.content)

    if merged.strip() == original.strip():
        return f"[{label}] No new content — already present."

    added = set(merged.splitlines()) - set(original.splitlines())
    preview = "\n".join(merged.splitlines()[:40])
    summary = (f"[{label}] {'DRY RUN — ' if params.dry_run else ''}"
               f"Merged {len(added)} new line(s).\n\n--- Preview ---\n{preview}")
    if not params.dry_run:
        target.write_text(merged, encoding="utf-8")
    return summary


@mcp.tool(name="memory_list_projects",
          annotations={"title": "List Claude Code projects", "readOnlyHint": True,
                        "destructiveHint": False, "idempotentHint": False, "openWorldHint": False})
async def memory_list_projects() -> str:
    """List all projects in ~/.claude/projects/ with git remote names."""
    _ensure_dirs()
    if not PROJECTS_DIR.exists():
        return json.dumps([], indent=2)
    full = _discover_projects()
    local = set(_load_local_map())
    shared = set(_load_shared_map())
    results = []
    for folder in sorted(PROJECTS_DIR.iterdir()):
        if not folder.is_dir():
            continue
        h = folder.name
        inf = full.get(h, {})
        mem = folder / "CLAUDE.md"
        results.append({
            "hash": h,
            "remote": inf.get("remote") or "unknown",
            "path": inf.get("path") or "unknown (check other machines)",
            "has_memory": mem.exists() and mem.stat().st_size > 0,
            "last_modified": (datetime.fromtimestamp(mem.stat().st_mtime)
                              .strftime("%Y-%m-%d %H:%M") if mem.exists() else None),
            "source": "local" if h in local else "shared" if h in shared else "unknown",
        })
    return json.dumps(results, indent=2)


@mcp.tool(name="memory_sync_status",
          annotations={"title": "Sync status + capability drift report", "readOnlyHint": True,
                        "destructiveHint": False, "idempotentHint": True, "openWorldHint": False})
async def memory_sync_status() -> str:
    """Check Syncthing health, machine role, and capability drift."""
    cfg = _load_config()
    key = _syncthing_key()
    claude_json = find_claude_json()

    out: dict = {
        "machine_name": cfg.get("machine_name"),
        "role": cfg.get("role", "replica"),
        "is_wsl": cfg.get("is_wsl", False),
        "syncthing_running": False,
        "claude_folder_found": False,
        "folder_mode": None,
        "folder_state": None,
        "connected_peers": 0,
        "errors": [],
        "capability_drift": [],
    }

    # Syncthing check
    folders = _st_get("/rest/config/folders", key)
    if folders is None:
        out["errors"].append("Syncthing not reachable at localhost:8384.")
    else:
        out["syncthing_running"] = True
        conns = _st_get("/rest/system/connections", key) or {}
        out["connected_peers"] = sum(
            1 for v in conns.get("connections", {}).values() if v.get("connected"))
        cl_str = str(CLAUDE_DIR)
        for folder in folders:
            if cl_str not in folder.get("path", ""):
                continue
            out["claude_folder_found"] = True
            out["folder_mode"] = folder.get("type")
            db = _st_get(f"/rest/db/status?folder={folder['id']}", key) or {}
            out["folder_state"] = db.get("state")
            if db.get("errors"):
                out["errors"].extend(db["errors"])
            conflicts = list(CLAUDE_DIR.rglob("*.sync-conflict-*"))
            if conflicts:
                out["errors"].append(
                    f"{len(conflicts)} conflict file(s): "
                    + ", ".join(str(c) for c in conflicts[:3]))
            break

    # Capability drift check
    manifest = _load_manifest()
    manifest_servers = set(manifest.get("servers", {}).keys())
    try:
        current_cfg = json.loads(claude_json.read_text()) if claude_json.exists() else {}
        applied = set(current_cfg.get("mcpServers", {}).keys())
        not_applied = manifest_servers - applied
        not_in_manifest = applied - manifest_servers - {"memory", "claude_context"}
        if not_applied:
            out["capability_drift"].append(
                f"In manifest but NOT in claude.json: {sorted(not_applied)} "
                "— run capabilities_apply() to fix.")
        if not_in_manifest:
            out["capability_drift"].append(
                f"In claude.json but NOT in manifest: {sorted(not_in_manifest)} "
                "— run capabilities_export() on master to capture these.")
    except Exception as e:
        out["capability_drift"].append(f"Could not check drift: {e}")

    return json.dumps(out, indent=2)


@mcp.tool(name="memory_register",
          annotations={"title": "Register a project path", "readOnlyHint": False,
                        "destructiveHint": False, "idempotentHint": True, "openWorldHint": False})
async def memory_register(params: RegisterInput) -> str:
    """Manually register a local project path for name resolution."""
    _ensure_dirs()
    repo = Path(params.path).expanduser().resolve()
    if not repo.exists():
        return f"Error: Path '{repo}' does not exist."
    existing = {p.name for p in PROJECTS_DIR.iterdir() if p.is_dir()}
    local = _load_local_map()
    shared = _load_shared_map()
    remote = _git_remote(repo) or str(repo)
    matched = []
    shared_dirty = False
    for candidate in _compute_hashes(repo):
        if candidate not in existing:
            continue
        local[candidate] = {"path": str(repo), "remote": remote}
        matched.append(candidate)
        if _is_master() and candidate not in shared:
            shared[candidate] = {"remote": remote}
            shared_dirty = True
    if not matched:
        return (f"No matching hash folder for '{repo}'.\n"
                "Open the project in Claude Code first so it creates the hash folder.")
    _save_local_map(local)
    if shared_dirty:
        _save_shared_map(shared)
    return (f"Registered '{repo}' → {remote}\nHash(es): {matched}\n"
            f"Shared map updated: {shared_dirty}")


@mcp.tool(name="memory_config",
          annotations={"title": "View/update machine config", "readOnlyHint": False,
                        "destructiveHint": False, "idempotentHint": True, "openWorldHint": False})
async def memory_config(params: ConfigInput) -> str:
    """View or update this machine's mcp_config.json (not synced)."""
    cfg = _load_config()
    changed = False
    if params.role is not None:
        if params.role not in ("master", "replica"):
            return "Error: role must be 'master' or 'replica'."
        cfg["role"] = params.role
        changed = True
    if params.machine_name is not None:
        cfg["machine_name"] = params.machine_name
        changed = True
    if params.scan_dirs is not None:
        cfg["scan_dirs"] = params.scan_dirs
        changed = True
    if changed:
        _save_config(cfg)
    return f"{'Updated' if changed else 'Current'} config — {cfg.get('machine_name')}:\n\n" \
           + json.dumps(cfg, indent=2)


# ── Capability tools ──────────────────────────────────────────────────────────

@mcp.tool(name="capabilities_export",
          annotations={"title": "Export current MCPs to portable manifest",
                        "readOnlyHint": False, "destructiveHint": False,
                        "idempotentHint": False, "openWorldHint": False})
async def capabilities_export(params: ExportInput) -> str:
    """(Run on master) Snapshot the current claude.json into a portable
    mcp_servers.json that replicas can apply."""
    _ensure_dirs()
    claude_json = find_claude_json()
    if not claude_json.exists():
        return f"Error: {claude_json} not found. Register some MCP servers first."

    try:
        current = json.loads(claude_json.read_text())
    except Exception as e:
        return f"Error reading {claude_json}: {e}"

    manifest = _load_manifest()
    servers = manifest.setdefault("servers", {})
    exported = []
    skipped = []
    home_str = str(Path.home())

    for name, entry in current.get("mcpServers", {}).items():
        cmd = entry.get("command", "")
        args = entry.get("args", [])
        env = entry.get("env", {})
        env_keys = {k: f"${k}" for k in env} if params.include_env_keys else {}

        # Python script
        if cmd in ("python", "python3") and args:
            script_path = Path(args[0])
            try:
                rel = script_path.relative_to(Path.home())
                base_dir = "~"
                script = str(rel)
            except ValueError:
                base_dir = str(script_path.parent)
                script = script_path.name
            servers[name] = {
                "type": "python_script",
                "base_dir": base_dir,
                "script": script,
                "args": args[1:],
                "env": env_keys,
                "description": f"Exported from {socket.gethostname()}",
            }
            exported.append(name)
            continue

        # npm / npx
        if "npx" in cmd and args:
            pkg = next((a for a in args if not a.startswith("-")), None)
            if pkg:
                servers[name] = {
                    "type": "npm",
                    "package": pkg,
                    "args": [a for a in args if a not in ("-y", pkg)],
                    "env": env_keys,
                    "description": f"Exported from {socket.gethostname()}",
                }
                exported.append(name)
                continue

        # Binary / other
        if cmd:
            cmd_portable = cmd.replace(home_str, "~")
            servers[name] = {
                "type": "binary",
                "command": cmd_portable,
                "args": args,
                "env": env_keys,
                "description": f"Exported from {socket.gethostname()}",
            }
            exported.append(name)
            continue

        skipped.append(name)

    manifest["exported_from"] = socket.gethostname()
    manifest["exported_at"] = datetime.now().isoformat()
    manifest["version"] = 1
    _save_manifest(manifest)

    lines = [
        f"Exported {len(exported)} server(s) to {MCP_MANIFEST}",
        f"Exported: {exported}",
    ]
    if skipped:
        lines.append(f"Skipped (unrecognised format): {skipped}")
    lines += [
        "",
        "Syncthing will propagate this to all replicas.",
        "On each replica, run:  capabilities_apply()  to apply.",
    ]
    return "\n".join(lines)


@mcp.tool(name="capabilities_apply",
          annotations={"title": "Apply manifest to local claude.json configs",
                        "readOnlyHint": False, "destructiveHint": False,
                        "idempotentHint": True, "openWorldHint": False})
async def capabilities_apply(params: ApplyInput) -> str:
    """Apply capabilities/mcp_servers.json to this machine's Claude configs."""
    if not MCP_MANIFEST.exists():
        return (
            "No manifest found at ~/.claude/capabilities/mcp_servers.json.\n"
            "On your master machine, run capabilities_export() first."
        )

    manifest = _load_manifest()
    servers = manifest.get("servers", {})

    applied = {}
    remote = []
    skipped = []

    for name, defn in servers.items():
        entry = _resolve_server_entry(name, defn)
        if entry is None:
            skipped.append({
                "name": name,
                "reason": f"Executable not found on this machine ({defn.get('type')}). "
                          "Install it and re-run.",
            })
            continue
        if defn.get("type") == "remote":
            remote.append({"name": name, "url": entry["url"]})
        else:
            if not entry.get("env"):
                entry.pop("env", None)
            applied[name] = entry

    # Always include ourselves
    python = shutil.which("python3") or shutil.which("python") or "python3"
    applied["claude_context"] = {
        "command": python,
        "args": [str(Path(__file__).resolve())],
    }

    lines = [
        f"Manifest: {len(servers)} server(s) defined",
        f"Applied:  {sorted(applied.keys())}",
    ]
    if skipped:
        lines.append(f"Skipped:  {[s['name'] for s in skipped]}")
        for s in skipped:
            lines.append(f"  - {s['name']}: {s['reason']}")

    if not params.dry_run:
        written = _write_mcp_configs(applied, remote)
        lines.append(f"\nWritten to:")
        for p in written:
            lines.append(f"  {p}")
        lines.append("\nRestart Claude Code / Claude Desktop to load the new config.")
    else:
        lines.append("\n[DRY RUN — nothing written]")
        lines.append("Would write:\n" + json.dumps({"mcpServers": applied}, indent=2)[:800])

    return "\n".join(lines)


@mcp.tool(name="capabilities_status",
          annotations={"title": "Show capability diff across machines",
                        "readOnlyHint": True, "destructiveHint": False,
                        "idempotentHint": True, "openWorldHint": False})
async def capabilities_status() -> str:
    """Compare what's in the manifest vs what's applied locally."""
    manifest = _load_manifest()
    defined = manifest.get("servers", {})
    claude_json = find_claude_json()

    try:
        current = json.loads(claude_json.read_text()) if claude_json.exists() else {}
    except Exception:
        current = {}
    applied = current.get("mcpServers", {})

    rows = []
    all_names = sorted(set(defined) | set(applied) - {"memory", "claude_context"})

    for name in all_names:
        in_manifest = name in defined
        in_applied = name in applied
        resolvable = _resolve_server_entry(name, defined[name]) is not None \
                     if in_manifest else None

        if in_manifest and in_applied:
            status = "synced"
        elif in_manifest and not in_applied and resolvable:
            status = "in manifest, not applied — run capabilities_apply()"
        elif in_manifest and not in_applied and not resolvable:
            status = "needs install on this machine"
        elif not in_manifest and in_applied:
            status = "applied locally, not in manifest — run capabilities_export() on master"
        else:
            status = "—"

        rows.append(f"  {name:<30} {status}")

    if not rows:
        return "No MCP servers defined yet. Run capabilities_export() on your laptop first."

    cfg = _load_config()
    header = (
        f"Machine:  {cfg.get('machine_name')}  [{cfg.get('role')}]\n"
        f"Manifest: {MCP_MANIFEST}\n"
        f"Applied:  {claude_json}\n"
        f"\n{'Server':<32} Status\n" + "-" * 60
    )
    return header + "\n" + "\n".join(rows)


# ── Entry point ───────────────────────────────────────────────────────────────

def main():
    mcp.run()


if __name__ == "__main__":
    main()
