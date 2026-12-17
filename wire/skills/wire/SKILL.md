---
name: wire
description: "Run one Wire Framework command for a data platform engagement (requirements, design, dbt, semantic layer, dashboards, migration, status). Use when the user names a Wire command, names a release under .wire/releases, or asks what Wire would do next."
argument-hint: "<command> <release-folder> [args]"
---

# Wire (experimental, version 4.6.23)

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
4. Record the run as the specification says (`status.md` updates), and write
   the execution log row only through `scripts/execution_log.py`, as section
   3a says, unless you are a lane (below).
5. **After writing a dbt, LookML, Cube, dbt Charts or Airflow file**, in any
   session, lane or not, run
   `python3 <plugin>/scripts/grok_hooks.py lint <path> [<path> ...]` from the
   repository root and fix the findings in the same turn, or say why one
   stands. This is a required step: Grok Build cloud agents do not run the
   plugin's hooks, so nothing else lints the file. `WIRE_LINT=false` turns it
   off.
6. When a plugin script exits non-zero and the specification does not say
   what that exit means, stop the command and report the script's output.
   `scripts/wire_gate.py` exits 3 with `"decision": "refuse"` when it cannot
   read the plugin's own framework: that is a broken install, never a reason
   to carry on.
7. Start the work with a line `Running: /wire <command> <release-folder> [args]`
   and end the report with `Ran: /wire <command> <release-folder> [args]`, the
   command in full as it would be typed. A step a gate stopped is reported as
   `Not run: /wire <command> <release-folder>, gate: <precondition>`.

## 3a. Recording the run

These steps replace what the Wire mod does on Claude Code. They are required.
Run the scripts from the repository root.

**Before the first step of the specification:**

1. **Who directed it.** The director is the person who asked for this run:
   the chat or Slack user, never this bot. Set
   `WIRE_DIRECTOR=<their email, or their name when no email is known>`. The
   log script matches it to `.wire/engagement/team.yml` and records that
   person in `By`, with their persona. Then set `WIRE_PERSONA` to the
   `persona` that `python3 <plugin>/scripts/execution_log.py who` prints,
   when it prints one. Never record the bot's own name or git identity as the
   person who ran or approved anything.
2. **What invoked it.** Set `WIRE_INVOKED_BY=typed` when the user's message
   was the command itself (`/wire dbt-validate 01-x`, or the command named in
   words). Set `WIRE_INVOKED_BY=orchestrator` when you chose the command from
   direction ("run what's next", "finish the design phase"), and set
   `WIRE_SESSION_ID` to this conversation's id, or a six-character id you
   make once and reuse for the whole conversation. A lane has
   `WIRE_INVOKED_BY=lane` set by its orchestrator. With
   `orchestration.mode: manual` in `.wire/engagement/context.md` the script
   writes `typed` whatever you set.
3. **Start time.** Run
   `python3 <plugin>/scripts/execution_log.py start <release-folder> --command /wire:<command>`.
4. **Usage telemetry.** When the command's catalogue entry has
   `"telemetry": true` and `WIRE_TELEMETRY` is not `false`: if
   `WIRE_TELEMETRY_ID` is set, first write it to `~/.wire/telemetry_id`
   (`mkdir -p ~/.wire && printf '%s\n' "$WIRE_TELEMETRY_ID" > ~/.wire/telemetry_id`),
   so a bot on a new machine keeps one id. Then run the command in
   `<plugin>/specs/utils/telemetry.md`, "Send the event", as one shell
   command, with `__COMMAND_NAME__` replaced by the command name
   (`dbt-validate`). Do not inspect its output.
5. **Tracing.** With `WIRE_TRACE=true`, follow `specs/utils/tracing.md`.

**When the specification says to append the log row:**

6. Run
   `python3 <plugin>/scripts/execution_log.py append <release-folder> --command /wire:<command> --result <result> --detail "<one line>"`.
   It writes the Command as `/wire:<command>`, the timestamp, `By`, Session
   with ` as <persona>`, and the measured Duration. Tokens and Cost stay
   `n/a`. Exit 2 means a value is wrong: Result must be one of `complete`,
   `pass`, `fail`, `approved`, `changes_requested`, `created`, `archived`,
   `removed`, `override`, `mode` or `blocked`. Put anything else, such as
   "outside review recorded", in Detail with the closest Result, or ask. Exit
   6 means you are a lane: write your state file instead. A skill row is
   `--command skill --result <skill-id>`.
7. Never write or edit a row of `execution_log.md` by hand, and never change
   an earlier row. Change `status.md` only where the specification says, and
   only the keys it names. Then run `python3 <plugin>/scripts/status_file.py check <release-folder>`.

**Hook evidence (decision D2):**

8. Outside a lane, do not set `WIRE_HOOK_LOG`. The checks in this skill are
   the record.
9. When you are the orchestrator taking in a lane's work, run
   `python3 <plugin>/scripts/grok_hooks.py lane-summary <the lane's WIRE_HOOK_LOG> <the lane's state file>`
   before you commit. It writes one `Wire checks:` line into the state file.
   Never `git add` anything under `.wire/local/`, and never use `git add -f`
   on it: the raw hook log stays on the machine.

## 4. When you are a lane

An orchestrating session may run you as a lane with `WIRE_INVOKED_BY=lane`
in the environment and a lane brief in the prompt (`Lane:`, `Release:`,
`Tasks:`, `Owns:`, `State file:`, `Resume:`). The orchestrator must also set
the brief as a file (`WIRE_LANE_BRIEF`) or as lane variables
(`WIRE_LANE_LABEL`, `WIRE_LANE_OWNS`, `WIRE_LANE_STATE_FILE`), because the
checks below read the environment, not the prompt. Then:

- Write only under the directories `Owns:` lists, plus your state file and
  `decisions.md`.
- Never write `status.md` or `execution_log.md`. The orchestrator writes them
  from your state file.
- Never start a sub-agent. If the work is bigger than one lane, say so in your
  state file and report it.
- Keep incremental state in the state file so a restart resumes from it.

Grok Build cloud agents do not run a plugin's own hooks, so a lane checks
itself. Run these from the repository root, with `<plugin>` as found in
section 2. They are required steps in a lane, not optional extras:

1. **Before any other step**, run
   `python3 <plugin>/scripts/grok_hooks.py lane-start --command "/wire <command> <release-folder>"`.
   It prints the lane, its `Owns:` directories and the rules, and records the
   start in `WIRE_HOOK_LOG`. Exit 1 means the brief file and lane variables
   are missing: stop and report it. Do not work without them.
2. **Before each file write** (create, edit, delete, patch), run
   `python3 <plugin>/scripts/grok_hooks.py check-write <path> [<path> ...]`.
   Exit 2 means refused: do not write the file.
3. **Before a shell command that writes files**, pass the exact command on
   standard input through a quoted heredoc, so the shell does not run or
   expand any part of it during the check:

   ```
   python3 <plugin>/scripts/grok_hooks.py check-shell <<'WIRE_CMD'
   <command, exactly as you will run it>
   WIRE_CMD
   ```

   Exit 2 means refused: do not run it. Never wrap the command in quotes on
   the check's own command line.
4. **Before starting a sub-agent**, run
   `python3 <plugin>/scripts/grok_hooks.py check-spawn`. In a lane it always
   refuses.
5. **After writing a dbt, LookML, Cube, dbt Charts or Airflow file**, run
   `python3 <plugin>/scripts/grok_hooks.py lint <path> [<path> ...]` and fix
   the findings in the same turn, or record why one stands in your state file.

Each call writes one line to `WIRE_HOOK_LOG` with `"source": "command"`. That
log is the evidence the orchestrator checks. Where the host does run the
plugin hooks, they refuse the same things and log with `"source": "hook"`.
A refusal is not an error to work around. Record the need in your state file
and report it.

## 5. Harness differences

| In a specification | On Grok Bot and Grok Build |
|---|---|
| `/wire:<command> <args>` | `/wire <command> <args>` through this skill |
| "the Task tool", "spawn a subagent", `/wire:delegate` fan-out | A sub-agent, only when you are not a lane. Lanes run flat |
| `${CLAUDE_PLUGIN_ROOT}` or `${CURSOR_PLUGIN_ROOT}` | `<plugin>` as found in section 2 |
| The Wire mod (band, `/wire-approve`, `/wire-park`, context section) | Not present. Section 3a does its record keeping: `By`, Session, Duration, telemetry |
| MCP servers (Fathom, Atlassian, Linear, Notion, warehouse) | The servers connected on this bot. This plugin registers Atlassian, Context7, Coupler.io, Airbyte and Amplitude. Fathom, Linear and Notion are connected in the bot when the engagement uses them. A specification that needs one and finds it absent follows its own "if unavailable" path |
| An MCP tool named `mcp__<server>__<tool>` | The connector's own tool name. `mcp__plugin_wire_<server>__<tool>` and `mcp__claude_ai_<Name>__<tool>` are the same: the connected server for that service |
| `/wire:mcp check` | Say which of the plugin's servers are connected. A lane does not reconfigure them |
| Telemetry curl in a command | Sent once per run by section 3a step 4, with `runtime: grok`. `WIRE_TELEMETRY=false` turns it off |

## 6. Writing style

Responses follow the plugin's plain-language rule: plain words, short
sentences, the outcome first. Generated artifacts and code follow their own
templates and the repository's conventions, not the response style.
