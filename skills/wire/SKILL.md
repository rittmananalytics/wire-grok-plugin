---
name: wire
description: "Run one Wire Framework command for a data platform engagement (requirements, design, dbt, semantic layer, dashboards, migration, status). Use when the user names a Wire command, names a release under .wire/releases, or asks what Wire would do next."
argument-hint: "<command> <release-folder> [args]"
---

# Wire (experimental, version 4.6.14)

This skill runs one Wire command. A Wire command is a workflow specification
(a markdown file) that says, step by step, what to read, what to produce, what
to check and what to record. The specification is the instruction set. Follow
it in order. Do not improvise a shorter route.

The Claude Code plugin is the reference runtime. On Grok Bot and Grok Build the
same specifications run through this skill. Where a specification names a
Claude Code feature, use the mapping in "Harness differences" below.

## 1. Resolve the command

The user writes `/wire <command> <release-folder> [args]`, or names the command
in words ("run the dbt validate for 02-data-foundation").

1. Read `references/commands.json` next to this file. Each entry has
   `command` (the name as typed, for example `dbt-generate`), `spec` (the
   specification path), `description`, `arguments` and `telemetry`.
2. Match `<command>` exactly. A name typed with a colon or slash
   (`session:start`, `session/start`) is the same command as `session-start`.
3. No exact match: list the three closest names with their descriptions and
   stop. Never run a guessed command.

## 2. Find the plugin files

This file is `<plugin>/skills/wire/SKILL.md`. The plugin root is two
directories up from it. `CURSOR_PLUGIN_ROOT` is the same directory when the
host sets it. Everything a specification refers to lives there:

| A specification says | Read |
|---|---|
| `specs/<path>.md` | `<plugin>/specs/<path>.md` (a spec that matches a command name is that command; run it through this skill) |
| `TEMPLATES/<file>` | `<plugin>/TEMPLATES/<file>` |
| `scripts/<name>.py` or `wire/scripts/<name>.py` | `<plugin>/scripts/<name>.py`, run with `python3` |
| `wire/conventions/<domain>.yml` | `.wire/conventions/<domain>.yml` in the repository if it exists, else `<plugin>/conventions/<domain>.yml` |
| `release-types/<type>.yaml` | `<plugin>/release-types/<type>.yaml` |
| `bi_pairs/`, `platform_pairs/`, `data_apps/` | the same folders under `<plugin>/` |
| `.wire/` | `.wire/` in the current repository (engagement context, releases, status files) |

## 3. Run the specification

1. Read `<plugin>/specs/<spec>.md` in full.
2. Run its precondition gate when it has one (`specs/utils/precondition_gate.md`),
   including the status file check (`scripts/status_file.py check`). A failed
   gate stops the command. Say which precondition failed and what would clear it.
3. Follow the steps in order. Ask the user at the points where the
   specification asks. Make no decision the specification reserves for a person.
4. Record the run as the specification says (`specs/utils/execution_log.md`,
   `status.md` updates), unless you are a lane (below).
5. Start the work with a line `Running: /wire <command> <release-folder> [args]`
   and end the report with `Ran: /wire <command> <release-folder> [args]`, the
   command in full as it would be typed. A step a gate stopped is reported as
   `Not run: /wire <command> <release-folder>, gate: <precondition>`.

## 4. When you are a lane

An orchestrating session may run you as a lane with `WIRE_INVOKED_BY=lane`
in the environment and a lane brief in the prompt (`Lane:`, `Release:`,
`Tasks:`, `Owns:`, `State file:`, `Resume:`). Then:

- Write only under the directories `Owns:` lists, plus your state file and
  `decisions.md`.
- Never write `status.md` or `execution_log.md`. The orchestrator writes them
  from your state file.
- Never start a sub-agent. If the work is bigger than one lane, say so in your
  state file and report it.
- Keep incremental state in the state file so a restart resumes from it.

The plugin hooks (`scripts/grok_hooks.py`) refuse a write or spawn that breaks
these rules. A refusal is not an error to work around. Record the need in your
state file and report it.

## 5. Harness differences

| In a specification | On Grok Bot and Grok Build |
|---|---|
| `/wire:<command> <args>` | `/wire <command> <args>` through this skill |
| "the Task tool", "spawn a subagent", `/wire:delegate` fan-out | A sub-agent, only when you are not a lane. Lanes run flat |
| `${CLAUDE_PLUGIN_ROOT}` or `${CURSOR_PLUGIN_ROOT}` | `<plugin>` as found in section 2 |
| The Wire mod (band, `/wire-approve`, `/wire-park`, context section) | Not present. The commands' own steps carry the same record keeping |
| MCP servers (Fathom, Atlassian, Linear, Notion, warehouse) | The servers connected on this bot. This plugin registers Atlassian, Context7, Coupler.io, Airbyte and Amplitude. Fathom, Linear and Notion are connected in the bot when the engagement uses them. A specification that needs one and finds it absent follows its own "if unavailable" path |
| An MCP tool named `mcp__<server>__<tool>` | The connector's own tool name. `mcp__plugin_wire_<server>__<tool>` and `mcp__claude_ai_<Name>__<tool>` are the same: the connected server for that service |
| `/wire:mcp check` | Say which of the plugin's servers are connected. A lane does not reconfigure them |
| Telemetry curl in a command | Do not send it. Say that usage telemetry is not recorded on this runtime |

## 6. Writing style

Responses follow the plugin's plain-language rule: plain words, short
sentences, the outcome first. Generated artifacts and code follow their own
templates and the repository's conventions, not the response style.
