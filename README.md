# Wire for Grok Bot (experimental, version 4.6.24)

This is the Grok Bot target of the Wire Framework, built by
`wire/scripts/build-packages.sh` from the same specifications as the Claude
Code plugin. It is experimental. The Claude Code plugin remains the reference
runtime.

Grok Bot installs the same plugins as Grok Build (a `.cursor-plugin/plugin.json`
manifest, skills, agents, rules, command hooks and MCP servers). The Claude
Code package is not that format: its manifest is `.claude-plugin/plugin.json`,
its hooks are TypeScript function hooks, and it ships one command file per
Wire command. This package is the one Grok Bot loads.

## What is in the package

| Path | What it is |
|---|---|
| `.cursor-plugin/plugin.json` | Plugin manifest |
| `.cursor-plugin/marketplace.json` (repository root) | Marketplace manifest. It lists one plugin, `wire`, in the `wire/` folder. Every other path in this table is inside `wire/` |
| `commands/wire-*.md` | 14 slash commands for Wire's top-level commands (`/wire-new`, `/wire-status`, `/wire-help` and others). Each hands off to the `wire` skill. They are prefixed so Grok's own `/new`, `/status`, `/help` and `/mcp` keep working |
| `skills/wire/` | The `/wire` dispatcher skill and `references/commands.json` (name, spec path, description, arguments) |
| `skills/dbt-development/`, `skills/lookml-content-authoring/`, `skills/cube/` | The authoring skills, unchanged from the Claude plugin |
| `agents/*.md` | The lane agents, generated from `wire/agents/<lane>/AGENT.md` |
| `rules/plain-language.mdc` | Response style, applied on every turn |
| `rules/wire-guide.mdc` | How to use Wire in Grok Bot: which command to suggest, the order of work, and how to run commands. Loaded when the conversation is about Wire, not on every turn |
| `hooks/hooks.json`, `scripts/grok_hooks.py` | Lane rules and convention lint, as command hooks |
| `mcp.json` | Atlassian, Context7, Coupler.io, Airbyte and Amplitude. Fathom has no public URL, so it is not registered. Add your organisation's Fathom server yourself |
| `specs/`, `TEMPLATES/`, `scripts/`, `conventions/`, `release-types/`, `bi_pairs/`, `platform_pairs/`, `data_apps/` | The spec corpus and the deterministic tools the specs call |

One dispatcher skill, not one skill per command. A skills list of a few
hundred entries would crowd the context window. The dispatcher reads the
catalogue and the one specification it needs.

## Install

The package is published on its own, at
`https://github.com/rittmananalytics/wire-grok-plugin`. That repository is
public. The Wire source repository is not required.

```
git clone https://github.com/rittmananalytics/wire-grok-plugin.git
grok --plugin-dir wire-grok-plugin/wire
```

Or copy `wire-grok-plugin/wire` to `~/.grok/plugins/wire`.

Grok Bot uses the same plugin format. Load that directory as a local plugin.

To add it for a team in Grok Bot, register the repository as a marketplace:
`https://github.com/rittmananalytics/wire-grok-plugin`. Grok Bot reads
`.cursor-plugin/marketplace.json` and lists the `wire` plugin.

The hooks run `python3`. Grok loads them from the plugin's `hooks/hooks.json`, which needs `"version": 1` (Wire 4.6.15 and later). Do not also copy them into a user-level hooks file: both would load and each hook would run twice. They refuse a lane only when `WIRE_INVOKED_BY=lane`.
Ordinary chat is not a lane, so the rules stay off. Convention lint runs on
written dbt, LookML, Cube, dbt Charts and Airflow files unless `WIRE_LINT=false`.

`WIRE_ENFORCE=false` turns the lane rules off. `WIRE_PLUGIN_ROOT` overrides
where the lint script and conventions are found. The hook sets it from
`CURSOR_PLUGIN_ROOT` or from the plugin directory when those are present.

`WIRE_HOOK_LOG=<path>` appends one JSON line per hook call: time, event, tool, the files a write names, the lane label, the decision and its reason, and on a write the number of lint notes. It is the record that the hooks ran on a lane's own tool calls. An orchestrator can check it before it accepts a lane's work, rather than probing the hook afterwards. A failed write to the log never blocks a call.

**Record keeping (wire#481).** The `/wire` skill writes each execution log row through `scripts/execution_log.py`: `/wire:<command>` in Command, a Result from the spec's closed list, the person who directed the work in `By` (matched to `.wire/engagement/team.yml`, never the bot), Session (`typed` or `orchestrator [<id>]`, with the persona) and measured Duration. Tokens and Cost stay `n/a`. `execution_log.py check <log> --base <ref>` reports rows edited since a commit. Usage telemetry is sent once per command with `runtime: grok`; `WIRE_TELEMETRY=false` turns it off, and `WIRE_TELEMETRY_ID` keeps one id on a bot whose machine is replaced.

**Hook log.** Outside a lane the skill sets no `WIRE_HOOK_LOG`. For a lane, the orchestrator runs `grok_hooks.py lane-summary <log> <state file>` when it takes in the work, which writes one `Wire checks:` line into the lane's state file. Never commit `.wire/local/`, and never force-add it with `git add -f`: the raw log stays on the machine.

Grok Build cloud agents do not run a loaded plugin's own `hooks.json` (wire#473). So in a lane the `/wire` skill runs the same checks itself through `scripts/grok_hooks.py`: `lane-start` before any other step, `check-write` before each write, `check-shell` before a shell command that writes (the command on standard input through a quoted heredoc), `check-spawn` before a sub-agent, and `lint` after writing a dbt, LookML, Cube, dbt Charts or Airflow file. Exit 2 is a refusal. Each call writes a `WIRE_HOOK_LOG` line with `"source": "command"`; a line from a host hook has `"source": "hook"`. `lane-start` records whether any hook line is in the log yet, so the log shows whether the host ran the hooks. The checks read the lane from the environment (`WIRE_LANE_BRIEF`, or `WIRE_LANE_LABEL` and `WIRE_LANE_OWNS`), so the orchestrator must set it; a brief only in the prompt makes `lane-start` exit 1. Where the host runs them, the hooks are a second layer. Do not add a `.cursor/hooks.json` to the client repository to make them run.

## Using Wire in Grok Bot

Start with `/wire-start`. It asks a few questions and lists the commands to
run next. On a repository with no `.wire/` folder, run `/wire-new` to set up
the engagement and its first release.

| Command | Use it to |
|---|---|
| `/wire-start` | Find out what to do next |
| `/wire-new` | Set up an engagement, or add a release to one |
| `/wire-status [release-folder]` | See what is done, in progress and next |
| `/wire-work <release-folder> [ticket]` | Work one ticket in a release |
| `/wire-help [command]` | List the commands, or explain one |
| `/wire <command> <release-folder>` | Run any other command, for example `/wire requirements-generate 01-discovery` |

Each artifact in a release goes through three commands: generate, validate,
then review. `/wire-status` after each one shows the next step.

## Running a command

```
/wire status 02-data-foundation
/wire dbt-generate 02-data-foundation
```

The skill reads `skills/wire/references/commands.json`, then the matching file
under `specs/`, and follows it.

## What is not here

- The Wire mod (the status band, the release-context prompt section, and the
  instant commands `/wire-approve`, `/wire-park`, `/wire-handoff`). The
  command specifications carry the same record keeping.
- Per-command model stamping. The host chooses the model.
- Usage telemetry. The skill does not send the Segment event the Claude
  commands send.
- The orchestrator, the release claim, and the spend ledger. Those live in
  the Wire CLI, which this package does not run. A person can still set
  `WIRE_INVOKED_BY=lane` and the lane variables, and the `/wire` skill and
  the hooks enforce the three lane rules.

## Tests

`wire/tests/grok/validate_grok_packaging.py` checks the hook's decisions, the
agent conversion, and the built package.
