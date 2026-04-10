# ClaudeContext

Sync Claude Code capabilities (MCPs, agents, memories, project files) across all your machines. Your laptop is the master — every other install mirrors its full capability set.

## Quick Start

```bash
pip install -e .

# On your laptop (master)
claude-context-setup --master

# On any other machine (replica)
claude-context-setup --replica
```

## How It Works

1. **Master exports** — `capabilities_export()` snapshots your laptop's MCP servers into a portable `mcp_servers.json` manifest
2. **Syncthing propagates** — `~/.claude/` is synced across machines (memories, agents, project files, the manifest)
3. **Replicas apply** — `capabilities_apply()` regenerates each machine's local `claude.json` from the manifest, resolving paths for that OS

## What Syncs vs What Stays Local

| Syncs (via Syncthing) | Local Only (per-machine) |
|---|---|
| `CLAUDE.md` (global memory) | `project_map.json` (local paths) |
| `projects/*/memory/*` | `mcp_config.json` (role, machine name) |
| `agents/` (custom agent defs) | `.claude.json` / `claude.json` (generated) |
| `capabilities/mcp_servers.json` | `.credentials.json` (OAuth tokens) |
| `shared_project_map.json` | `settings.local.json` |
| `scheduled-tasks/`, `hooks/` | Conversation logs, sessions, cache |
| `plugins/installed_plugins.json` | `plugins/cache/` (re-download) |

## MCP Tools

| Tool | Description |
|---|---|
| `memory_read` | Read global or per-project CLAUDE.md |
| `memory_write` | Smart-merge content into a CLAUDE.md (section-aware, idempotent) |
| `memory_list_projects` | List projects with git remote names |
| `memory_sync_status` | Syncthing health + capability drift report |
| `memory_register` | Manually bind a project path for name resolution |
| `memory_config` | View/update machine role and scan dirs |
| `capabilities_export` | (master) Snapshot MCPs into portable manifest |
| `capabilities_apply` | Apply manifest to local Claude configs |
| `capabilities_status` | Diff manifest vs applied — see what's in sync |

## Prerequisites

- **Python 3.10+**
- **Syncthing** — install from [syncthing.net](https://syncthing.net/downloads/), point it at `~/.claude/`
- **Tailscale** (optional) — for SSH access from work. Run `claude-context-setup --tailscale` for guide

## Windows / WSL

Claude Code on Windows runs inside WSL2. Syncthing runs on Windows but points at the WSL filesystem path.

```bash
claude-context-setup --windows-help   # full step-by-step guide
```

## Remote Access

```bash
claude-context-setup --tailscale      # Tailscale + SSH setup guide
```

All machines share the same synced `~/.claude/`. SSH into any home machine from work and you have full project knowledge, same MCP tools, same memories.

## Architecture

```
~/.claude/
  CLAUDE.md                    ← SYNCED  (global memory)
  projects/<hash>/memory/      ← SYNCED  (per-project memory)
  agents/                      ← SYNCED  (custom agent definitions)
  capabilities/
    mcp_servers.json           ← SYNCED  (master writes; replicas read)
  shared_project_map.json      ← SYNCED  (master writes; replicas read)
  .stignore                    ← SYNCED  (tells Syncthing what to skip)
  project_map.json             ← LOCAL   (paths differ per machine)
  mcp_config.json              ← LOCAL   (role, name, scan dirs)
  .claude.json                 ← LOCAL   (generated from manifest)
```

## License

MIT
