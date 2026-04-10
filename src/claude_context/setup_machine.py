#!/usr/bin/env python3
"""
setup_machine.py — mirror your laptop's Claude capabilities to any machine.

Usage:
  claude-context-setup                interactive
  claude-context-setup --master       configure as master (laptop)
  claude-context-setup --replica      configure as replica
  claude-context-setup --sync-caps    re-apply capability manifest (any machine)
  claude-context-setup --tailscale    print Tailscale remote-access setup guide
  claude-context-setup --windows-help print WSL/Windows setup guide
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import socket
import subprocess
import sys
from pathlib import Path

from claude_context.paths import (
    CLAUDE_DIR, CAPABILITIES_DIR, MCP_CONFIG_FILE, MCP_MANIFEST,
    STIGNORE_CONTENT, DEFAULT_SCAN_DIRS, CLAUDE_JSON_CANDIDATES,
    find_claude_json, desktop_config_paths, detect_wsl, IS_WSL, IS_WINDOWS,
    STIGNORE_FILE,
)


SERVER_PATH = Path(__file__).resolve().parent / "server.py"


# ── Helpers ───────────────────────────────────────────────────────────────────

def ask(prompt: str, default: str = "") -> str:
    try:
        val = input(f"{prompt} [{default}]: ").strip()
        return val or default
    except (EOFError, KeyboardInterrupt):
        return default


def banner(msg: str) -> None:
    print(f"\n{'─'*60}\n  {msg}\n{'─'*60}")


def check(msg: str) -> None:  print(f"  ✓  {msg}")
def warn(msg: str)  -> None:  print(f"  ⚠  {msg}")
def info(msg: str)  -> None:  print(f"     {msg}")
def err(msg: str)   -> None:  print(f"  ✗  {msg}")


# ── .stignore ─────────────────────────────────────────────────────────────────

def write_stignore() -> None:
    if STIGNORE_FILE.exists() and "project_map.json" in STIGNORE_FILE.read_text():
        check(".stignore already configured")
        return
    existing = STIGNORE_FILE.read_text() if STIGNORE_FILE.exists() else ""
    STIGNORE_FILE.write_text(
        existing.rstrip() + "\n\n" + STIGNORE_CONTENT if existing else STIGNORE_CONTENT
    )
    check(f"Wrote {STIGNORE_FILE}")


# ── mcp_config.json ───────────────────────────────────────────────────────────

def write_mcp_config(role: str, name: str, scan_dirs: list[str]) -> None:
    CLAUDE_DIR.mkdir(exist_ok=True)
    cfg = {
        "role": role,
        "machine_name": name,
        "os_type": platform.system().lower(),
        "scan_dirs": scan_dirs,
        "is_wsl": IS_WSL,
    }
    MCP_CONFIG_FILE.write_text(json.dumps(cfg, indent=2))
    check(f"Wrote mcp_config.json  (role={role}, machine={name})")


# ── MCP server registration ──────────────────────────────────────────────────

def write_mcp_entry(cfg_path: Path, entry: dict, label: str) -> bool:
    try:
        data = json.loads(cfg_path.read_text()) if cfg_path.exists() else {}
    except Exception:
        data = {}
    servers = data.setdefault("mcpServers", {})
    if "claude_context" in servers and servers["claude_context"].get("args") == entry.get("args"):
        check(f"Already registered in {label}")
        return True
    servers["claude_context"] = entry
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(json.dumps(data, indent=2))
    check(f"Registered in {label}  ({cfg_path})")
    return True


def register_mcp_server() -> None:
    """Register the ClaudeContext MCP server in both Claude Code and Desktop configs."""
    python_bin = shutil.which("python3") or shutil.which("python") or sys.executable
    entry = {"command": python_bin, "args": [str(SERVER_PATH)]}

    # Claude Code CLI
    claude_json = find_claude_json()
    write_mcp_entry(claude_json, entry, "Claude Code")

    # Claude Desktop (Chat + Cowork + Code tab)
    desktop_written = False
    for cfg_path in desktop_config_paths():
        if cfg_path.exists():
            write_mcp_entry(cfg_path, entry, "Claude Desktop (Chat+Cowork+Code)")
            desktop_written = True
            break
    if not desktop_written:
        info("Claude Desktop config not found (app not yet installed or launched).")
        info("After installing, run:  claude-context-setup --sync-caps")


# ── Capability apply (from manifest) ─────────────────────────────────────────

def apply_capabilities(dry_run: bool = False) -> None:
    """Read mcp_servers.json and regenerate claude.json + Desktop config."""
    if not MCP_MANIFEST.exists():
        warn("No manifest at ~/.claude/capabilities/mcp_servers.json")
        info("On your master machine: run capabilities_export() in Claude Code first.")
        return

    manifest = json.loads(MCP_MANIFEST.read_text())
    servers = manifest.get("servers", {})
    applied, skipped = {}, []

    python_bin = shutil.which("python3") or shutil.which("python") or sys.executable

    for name, defn in servers.items():
        kind = defn.get("type", "")
        env = {k: os.environ.get(k, f"SET_{k}_HERE")
               for k in defn.get("env", {})}

        if kind == "python_script":
            base = Path(defn.get("base_dir", "~")).expanduser()
            script = base / defn["script"]
            if not script.exists():
                skipped.append((name, f"script not found: {script}"))
                continue
            applied[name] = {"command": python_bin,
                              "args": [str(script)] + defn.get("args", [])}
            if env:
                applied[name]["env"] = env

        elif kind == "npm":
            npx = shutil.which("npx")
            if not npx:
                skipped.append((name, "npx not found — install Node.js"))
                continue
            applied[name] = {"command": npx,
                              "args": ["-y", defn["package"]] + defn.get("args", [])}
            if env:
                applied[name]["env"] = env

        elif kind == "binary":
            cmd = defn.get("command", "").replace("~", str(Path.home()))
            if not (shutil.which(cmd) or Path(cmd).exists()):
                skipped.append((name, f"binary not found: {cmd}"))
                continue
            applied[name] = {"command": cmd, "args": defn.get("args", [])}
            if env:
                applied[name]["env"] = env

        elif kind == "remote":
            info(f"Remote MCP '{name}' — add manually via Claude Desktop → Connectors")
            continue

    # Always include self
    applied["claude_context"] = {"command": python_bin, "args": [str(SERVER_PATH)]}

    if not dry_run:
        claude_json = find_claude_json()
        try:
            data = json.loads(claude_json.read_text()) if claude_json.exists() else {}
        except Exception:
            data = {}
        data["mcpServers"] = applied
        claude_json.parent.mkdir(parents=True, exist_ok=True)
        claude_json.write_text(json.dumps(data, indent=2))
        check(f"Applied {len(applied)} servers → {claude_json}")

        # Write Desktop config
        for cfg_path in desktop_config_paths():
            if cfg_path.exists():
                try:
                    data = json.loads(cfg_path.read_text())
                except Exception:
                    data = {}
                data["mcpServers"] = applied
                cfg_path.write_text(json.dumps(data, indent=2))
                check(f"Applied {len(applied)} servers → {cfg_path}")
                break
    else:
        info(f"DRY RUN — would apply: {sorted(applied.keys())}")

    if skipped:
        warn(f"Skipped {len(skipped)} server(s) — not installed on this machine:")
        for name, reason in skipped:
            info(f"  - {name}: {reason}")


# ── Tailscale guide ───────────────────────────────────────────────────────────

def print_tailscale_help() -> None:
    banner("Remote Access Setup — Tailscale")
    print("""
Tailscale gives every device a permanent private IP and lets you SSH
from work into any home machine without port forwarding or VPN config.
It is free for up to 100 devices on a personal account.

--- Step 1 — Install Tailscale on every device ---
  macOS/Linux:   curl -fsSL https://tailscale.com/install.sh | sh
  Windows:       https://tailscale.com/download/windows
  iOS/Android:   App Store / Play Store (for Dispatch from phone)

--- Step 2 — Sign in (same account on all devices) ---
  tailscale up
  # Opens browser for auth — use the same Google/GitHub account

--- Step 3 — Note each machine's Tailscale IP ---
  tailscale ip -4
  # e.g. 100.64.x.y  — stable across reboots, works anywhere

--- Step 4 — Add home machines to Claude Code (from work) ---
  In Claude Desktop → Code tab → environment dropdown:
    + Add SSH connection
      Host:          <tailscale-ip-of-home-machine>
      Username:      <your-linux-username>
      Identity File: ~/.ssh/id_rsa  (or leave blank for default)

  Claude Code then runs on the home machine — full MCP access,
  full project memory, everything mirrored.

--- Step 5 — Tailscale SSH (optional, cleaner) ---
  On home machines:
    tailscale up --ssh
  This lets Claude Code connect without managing SSH keys at all.
  Just use the hostname:  ssh user@<machine-name>

--- Step 6 — Keep machines accessible ---
  Prevent sleep (Linux):
    sudo systemctl mask sleep.target suspend.target hibernate.target
  macOS:  System Settings → Battery → Prevent sleep (when power adapter)
  Windows: Power Settings → Never sleep (plugged in)

--- Step 7 — Dispatch from phone ---
  Dispatch works phone → desktop (no VPN needed — QR code pairing).
  If you want to pick WHICH home machine handles a Dispatch task:
    - Leave only one machine's Claude Desktop open at a time, OR
    - Use scheduled tasks to route by machine tag in mcp_config.json

--- Redundancy: if laptop is off, connect to desktop ---
  All machines have the same synced ~/.claude/ (Syncthing).
  SSH into any home machine → full project knowledge available.
  Run capabilities_apply() after first connecting to a new machine.
""")


# ── Windows help ──────────────────────────────────────────────────────────────

def print_windows_help() -> None:
    banner("Windows Desktop Setup (WSL + Syncthing)")
    print("""
--- Step 1 — Install WSL2 ---
  PowerShell (Admin):  wsl --install
  Restart, set up Ubuntu.

--- Step 2 — Install Python + deps in WSL ---
  sudo apt update && sudo apt install python3 python3-pip git
  pip3 install claude-context

--- Step 3 — Run setup in WSL ---
  claude-context-setup --replica

--- Step 4 — Syncthing on Windows ---
  Download from https://syncthing.net/downloads/
  WSL ~/.claude path for Syncthing:
    Run in WSL:  wslpath -w ~/.claude
  Add that Windows path as folder, type: Receive Only.

--- Step 5 — Claude Desktop on Windows ---
  The desktop app config is at:
    %APPDATA%\\Claude\\claude_desktop_config.json
  setup.py writes this automatically from WSL via wslpath.

--- Cowork note ---
  Cowork is available on all Windows hardware.
  Requires Claude Desktop + Pro or Max plan.
  Memory persists within projects (not standalone sessions).
""")


# ── Main ──────────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(
        description="ClaudeContext — mirror Claude Code capabilities across machines"
    )
    parser.add_argument("--master", action="store_true",
                        help="Configure this machine as master (laptop)")
    parser.add_argument("--replica", action="store_true",
                        help="Configure this machine as a replica")
    parser.add_argument("--sync-caps", action="store_true",
                        help="Re-apply capability manifest to this machine's configs")
    parser.add_argument("--tailscale", action="store_true",
                        help="Print Tailscale remote-access setup guide")
    parser.add_argument("--windows-help", action="store_true",
                        help="Print WSL/Windows setup guide")
    args = parser.parse_args()

    if args.tailscale:
        print_tailscale_help()
        return

    if args.windows_help:
        print_windows_help()
        return

    if args.sync_caps:
        banner("Re-applying capability manifest")
        apply_capabilities()
        info("Restart Claude Code and Claude Desktop to load changes.")
        return

    # ── Full setup ────────────────────────────────────────────────────────────
    banner("ClaudeContext — full mirror setup")

    if IS_WSL:
        info("WSL2 detected.")
        try:
            r = subprocess.run(["wslpath", "-w", str(CLAUDE_DIR)],
                               capture_output=True, text=True, timeout=3)
            if r.returncode == 0:
                info(f"Add to Syncthing on Windows:  {r.stdout.strip()}")
        except Exception:
            pass

    # Role
    if args.master:
        role = "master"
    elif args.replica:
        role = "replica"
    else:
        print("\n  master  = laptop / primary (do most work here)")
        print("  replica = desktop, server, backup")
        role = ask("\n  Role for this machine", "replica")
        if role not in ("master", "replica"):
            role = "replica"

    # Machine name
    name = socket.gethostname() if (args.master or args.replica) \
           else ask("  Machine name", socket.gethostname())

    # Scan dirs
    found_dirs = [str(d) for d in DEFAULT_SCAN_DIRS if d.exists()]
    if not (args.master or args.replica):
        print(f"\n  Detected source dirs: {found_dirs}")
        extra = ask("  Add more (comma-separated, blank to skip)", "")
        if extra:
            found_dirs += [d.strip() for d in extra.split(",") if d.strip()]

    # Write files
    banner("Writing config files")
    CLAUDE_DIR.mkdir(exist_ok=True)
    CAPABILITIES_DIR.mkdir(parents=True, exist_ok=True)
    write_mcp_config(role, name, found_dirs)
    write_stignore()

    banner("Registering MCP server")
    register_mcp_server()

    # Apply manifest if it already exists (replica joining existing setup)
    if MCP_MANIFEST.exists():
        banner("Applying capability manifest")
        info("Found existing mcp_servers.json — applying to local configs.")
        apply_capabilities()
    elif role == "master":
        banner("Next: export your capabilities")
        info("You are the master. After setup, in Claude Code run:")
        info("  capabilities_export()   — captures all your current MCPs")
        info("  Syncthing will push mcp_servers.json to all replicas.")
        info("  On each replica, run:  claude-context-setup --sync-caps")

    # Syncthing mode guidance
    banner("Syncthing folder modes")
    if role == "master":
        info("This machine  →  sendreceive")
        info("Other active machines  →  sendreceive  (can write memory back)")
        info("Pure backup/NAS  →  receiveonly")
    else:
        info("This machine  →  sendreceive  (if running agents)")
        info("              →  receiveonly  (pure mirror/backup)")
    info("")
    info("Syncthing UI: http://localhost:8384")

    banner("Remote access")
    info("For SSH from work into these home machines:")
    info("  claude-context-setup --tailscale")

    banner("Done")
    print(f"""
  Verify everything is working:
    1. Restart Claude Code + Claude Desktop.
    2. Run:  memory_config()           — confirm role={role}
    3. Run:  memory_sync_status()      — check Syncthing + capability drift
    4. Run:  capabilities_status()     — see which servers are applied
    5. Run:  memory_list_projects()    — confirm projects are detected
""")


if __name__ == "__main__":
    main()
