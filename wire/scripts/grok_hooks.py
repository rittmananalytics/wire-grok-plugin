#!/usr/bin/env python3
"""Wire lane rules and lint-on-write as Grok Bot / Grok Build command hooks.

Lives at <plugin>/scripts/grok_hooks.py and is named by hooks/hooks.json.
Standard library only. No AI call. The decisions are the Codex hook's
(wire_hooks.py, which restates hooks/wire/lanes.ts and lint.ts). This file
translates the Grok Build hook payload and the permission JSON.

    python3 grok_hooks.py pre        # preToolUse
    python3 grok_hooks.py shell      # beforeShellExecution
    python3 grok_hooks.py mcp        # beforeMCPExecution
    python3 grok_hooks.py subagent   # subagentStart
    python3 grok_hooks.py post       # postToolUse (lint, and the spend ledger)

Grok Build sends one JSON object on stdin. A refusal prints both shapes the
host may read: {"permission": "deny", "decision": "deny", "reason": "...",
"user_message": "...", "agent_message": "..."}. Nothing on stdout allows the
call. postToolUse prints {"additional_context": "..."} when the convention
lint has findings.

A lane is known from the environment, the same variables wire_hooks.py reads
(WIRE_INVOKED_BY=lane, WIRE_LANE_BRIEF or WIRE_LANE_LABEL / WIRE_LANE_OWNS /
WIRE_LANE_STATE_FILE, WIRE_LANE_WAREHOUSE_SPEND, WIRE_ENFORCE=false).
WIRE_LINT=false turns the lint off.

WIRE_HOOK_LOG=<path> appends one JSON line per hook call: time, event, tool,
the files a write names, the lane label (null outside a lane), the decision
and its reason, and on postToolUse the number of lint notes. It is the record
that the hooks ran on a lane's own tool calls, so an orchestrator can accept a
lane's work on it. A failed write to the log never blocks the call. Off when
unset.

Command-side checks (wire#473). Grok Build cloud agents do not run a loaded
plugin's own hooks.json, so the /wire skill runs the same decisions itself in
a lane. These take arguments, not a JSON payload, and use the current
directory as the repository:

    python3 grok_hooks.py lane-start [--command "<wire command>"]
    python3 grok_hooks.py check-write <path> [<path> ...]
    python3 grok_hooks.py check-shell <<'WIRE_CMD'   (command on stdin)
    python3 grok_hooks.py check-spawn
    python3 grok_hooks.py lint <path> [<path> ...]

Exit 0 allows, exit 2 refuses (the reason is printed), exit 1 is lane-start
finding WIRE_INVOKED_BY=lane with no lane variables to enforce. Each call
writes a WIRE_HOOK_LOG line with "source": "command"; a line a host hook
writes has "source": "hook". lane-start reports whether any hook line is in
the log yet, so the record says whether the host ran the hooks.

    python3 grok_hooks.py lane-summary <hook-log> <state-file>

is the orchestrator's, at consolidation (wire#481, decision D2): it writes
one line, `Wire checks: <n> run, <r> refused, source: <hook|command>`, into
the lane's state file, which is committed with the work. The raw log stays in
.wire/local/ and is never committed.

Plugin hooks run with the plugin directory as the working directory.
CURSOR_PLUGIN_ROOT, when set, is copied to WIRE_PLUGIN_ROOT so the lint
script resolves. Otherwise the parent of this script's directory is used
when it contains conventions/.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
import time
from pathlib import Path

# Names with punctuation stripped. Edit, MultiEdit, NotebookEdit, create_file
# and str_replace_editor are included, plus any later name that contains one
# of EDIT_TOKENS. Read and Grep do not match.
EDIT_TOOLS = {
    "write", "delete", "strreplace", "searchreplace", "editnotebook", "applypatch",
    "edit", "multiedit", "notebookedit", "createfile", "strreplaceeditor",
}
EDIT_TOKENS = ("edit", "write", "delete", "patch", "notebook", "strreplace", "createfile")
PATH_KEYS = {"path", "file_path", "filepath", "target_file", "target_notebook", "notebook_path"}


def load_wire_hooks():
    """The shared decision module: beside this file in a built plugin, or the
    Codex packaging copy when the tests load this file from the source tree."""
    here = Path(__file__).resolve().parent
    # here is <plugin>/scripts in a build, or packaging/grok-plugin/scripts in the source tree.
    candidates = [
        here / "wire_hooks.py",
        here.parents[1] / "codex-plugin" / "install" / ".codex" / "hooks" / "wire_hooks.py",
    ]
    for path in candidates:
        if path.is_file():
            spec = importlib.util.spec_from_file_location("wire_hooks", path)
            mod = importlib.util.module_from_spec(spec)
            sys.modules["wire_hooks"] = mod
            spec.loader.exec_module(mod)  # type: ignore[union-attr]
            return mod
    raise ImportError("wire_hooks.py not found next to grok_hooks.py or in the Codex packaging tree")


hooks = load_wire_hooks()


def ensure_plugin_root() -> None:
    if os.environ.get("WIRE_PLUGIN_ROOT"):
        return
    for key in ("CURSOR_PLUGIN_ROOT", "GROK_PLUGIN_ROOT"):
        value = os.environ.get(key, "").strip()
        if value and Path(value).is_dir():
            os.environ["WIRE_PLUGIN_ROOT"] = value
            return
    root = Path(__file__).resolve().parents[1]
    if (root / "conventions").is_dir():
        os.environ["WIRE_PLUGIN_ROOT"] = str(root)


def as_object(value):
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip().startswith("{"):
        try:
            parsed = json.loads(value)
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def canonical_tool(payload: dict) -> tuple[str, dict]:
    """(tool name wire_hooks understands, tool input dict).

    Grok Build names an MCP tool `MCP:<tool>` on preToolUse, or the bare tool
    name plus mcp_server_name on beforeMCPExecution. wire_hooks matches
    `mcp__<server>__execute_sql` and `mcp__<server>__sql_exec`.
    """
    raw_input = payload.get("tool_input")
    tool_input = as_object(raw_input)
    if not tool_input and isinstance(raw_input, str) and "***" in raw_input and "File:" in raw_input:
        tool_input = {"patch": raw_input}
    name = str(payload.get("tool_name") or "")
    server = str(payload.get("mcp_server_name") or "")
    short = name.split(":", 1)[1] if name.startswith("MCP:") else name
    blob = f"{server} {name}".lower()
    if name.startswith("MCP:") or server:
        synth = _warehouse_server(server, short, blob) or server or "mcp"
        name = f"mcp__{synth}__{short}"
    return name, tool_input


def _warehouse_server(server: str, short: str, blob: str) -> str | None:
    """A server token wire_hooks.is_warehouse_write_tool will recognise.

    postToolUse often sends `MCP:execute_sql` with no mcp_server_name. The
    bare tool name is enough: execute_sql bills on BigQuery, sql_exec on
    Snowflake. A read-only call is left unmatched.
    """
    short_l = short.lower()
    if "readonly" in short_l:
        return None
    if short_l == "sql_exec" or short_l.endswith("sql_exec"):
        return server if "snowflake" in server.lower() else "snowflake"
    if short_l == "execute_sql" or short_l.endswith("execute_sql"):
        return server if "bigquery" in server.lower() else "bigquery"
    if "snowflake" in blob:
        return server or "snowflake"
    if "bigquery" in blob:
        return server or "bigquery"
    return None


def _tool_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (name or "").strip().lower())


def is_edit_tool(tool_name: str) -> bool:
    key = _tool_key(tool_name)
    return key in EDIT_TOOLS or any(token in key for token in EDIT_TOKENS)


def _collect_writes(value, paths: list[str], patches: list[str]) -> None:
    """Path keys, and any string that is an apply_patch body, at any depth."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key in PATH_KEYS and isinstance(item, str) and item.strip() and "***" not in item:
                paths.append(item.strip())
            elif isinstance(item, str) and "***" in item and "File:" in item:
                patches.append(item)
            else:
                _collect_writes(item, paths, patches)
    elif isinstance(value, list):
        for item in value:
            _collect_writes(item, paths, patches)


def write_paths(tool_name: str, tool_input: dict) -> list[str]:
    """Files an edit tool writes. Patch bodies are read from every string in
    the input, not only `command`, so ApplyPatch is covered when the patch
    sits under `patch` or `input`."""
    if not is_edit_tool(tool_name):
        return []
    paths: list[str] = []
    patches: list[str] = []
    _collect_writes(tool_input, paths, patches)
    for text in patches:
        paths.extend(hooks.patch_files(text))
    return paths


def deny(reason: str) -> dict:
    """Both refusal shapes. preToolUse and subagentStart may read `decision`.
    beforeShellExecution and beforeMCPExecution read `permission`."""
    return {
        "permission": "deny",
        "decision": "deny",
        "reason": reason,
        "user_message": reason,
        "agent_message": reason,
    }


def from_codex(decision: dict | None) -> dict | None:
    if not decision:
        return None
    specific = decision.get("hookSpecificOutput") or {}
    reason = specific.get("permissionDecisionReason") or decision.get("reason") or ""
    if specific.get("permissionDecision") == "deny" or decision.get("decision") == "block":
        return deny(reason)
    return None


def shell_payload(payload: dict) -> dict:
    """beforeShellExecution puts the command at the top level."""
    return {
        "cwd": payload.get("cwd") or os.getcwd(),
        "tool_name": "Shell",
        "tool_input": {"command": payload.get("command") or ""},
        "hook_event_name": payload.get("hook_event_name") or "beforeShellExecution",
    }


def pre(payload: dict, mode: str) -> dict | None:
    """The permission decision for one Grok event, or None to allow."""
    if mode == "shell":
        payload = shell_payload(payload)
        mode = "pre"
    cwd = payload.get("cwd") or os.getcwd()
    lane = hooks.lane_from_env(dict(os.environ), cwd)
    if mode == "subagent":
        if lane is None:
            return None
        return deny(hooks.refusal_flat(lane.label))
    name, tool_input = canonical_tool(payload)
    translated = {
        "cwd": cwd,
        "tool_name": name,
        "tool_input": tool_input,
        "hook_event_name": payload.get("hook_event_name") or mode,
    }
    decision = from_codex(hooks.pre_decision(translated, lane))
    if decision or lane is None:
        return decision
    for rel in write_paths(name, tool_input):
        path = hooks.absolute(rel, cwd)
        if hooks.is_record_file(path):
            return deny(hooks.refusal_record(lane.label, rel, lane.state_file))
        if hooks.allowed_exception(lane, path):
            continue
        if lane.owns and not any(hooks.is_under(path, owned) for owned in lane.owns):
            return deny(hooks.refusal_outside(lane.label, rel, lane.owns))
    return None


def lint_notes(paths: list[str], cwd: str, env: dict[str, str]) -> list[str]:
    if env.get("WIRE_LINT", "").strip().lower() == "false":
        return []
    root = hooks.plugin_root(env, Path(__file__).resolve().parent)
    if root is None:
        return []
    notes = []
    for rel in paths:
        path = hooks.absolute(rel, cwd)
        if not Path(path).is_file():
            continue
        try:
            text = Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        domain = hooks.domain_of(path, text)
        if domain is None:
            continue
        findings = hooks.lint_file(path, domain, root, cwd)
        if findings:
            notes.append(hooks.findings_note(domain, rel, findings))
    return notes


def post(payload: dict) -> dict | None:
    """additional_context for postToolUse, or None."""
    ensure_plugin_root()
    env = dict(os.environ)
    name, tool_input = canonical_tool(payload)
    cwd = payload.get("cwd") or os.getcwd()
    translated = {
        "cwd": cwd,
        "tool_name": name,
        "tool_input": tool_input,
        "tool_response": payload.get("tool_response", payload.get("tool_output")),
    }
    notes = []
    codex = hooks.post_decision(translated, env, Path(__file__).resolve().parent)
    if codex and codex.get("reason"):
        notes.append(codex["reason"])
    if hooks.tool_kind(name, tool_input) == "other":
        notes.extend(lint_notes(write_paths(name, tool_input), cwd, env))
    if not notes:
        return None
    return {"additional_context": "\n\n".join(notes)}


def write_log(entry: dict) -> None:
    """Append one WIRE_HOOK_LOG line, when the variable is set. A failed write
    is ignored: the log is evidence, never a reason to fail the call."""
    log_path = os.environ.get("WIRE_HOOK_LOG", "").strip()
    if not log_path:
        return
    try:
        line = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **entry}
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(line) + "\n")
    except Exception:
        pass


def log_call(mode: str, payload: dict, decision: dict | None) -> None:
    """One WIRE_HOOK_LOG line for this hook call, when the variable is set."""
    if not os.environ.get("WIRE_HOOK_LOG", "").strip():
        return
    try:
        cwd = payload.get("cwd") or os.getcwd()
        lane = hooks.lane_from_env(dict(os.environ), cwd)
        event = payload.get("hook_event_name") or mode
        if mode == "shell":
            name, tool_input = "Shell", {"command": payload.get("command") or ""}
        elif mode == "subagent":
            name, tool_input = "subagent", {}
        else:
            name, tool_input = canonical_tool(payload)
        if mode == "post":
            notes = (decision or {}).get("additional_context") or ""
            outcome, why = "allow", ""
            extra = {"lint_notes": notes.count("Wire conventions (") if notes else 0}
        else:
            outcome = "deny" if decision else "allow"
            why = (decision or {}).get("reason") or ""
            extra = {}
        entry = {
            "source": "hook",
            "event": event,
            "mode": mode,
            "tool_name": name,
            "paths": write_paths(name, tool_input) if mode in ("pre", "post") else [],
            "lane": getattr(lane, "label", None),
            "invoked_by": os.environ.get("WIRE_INVOKED_BY") or None,
            "decision": outcome,
            "reason": why[:300],
            # A shell command is logged only when refused, as wire_hooks.py does.
            "command": str(tool_input.get("command", ""))[:200] if mode == "shell" and decision else "",
            **extra,
        }
    except Exception:  # the log is evidence, never a reason to fail the call
        return
    write_log(entry)


# ------------------------------------------------- command-side checks (#473)

COMMAND_MODES = ("lane-start", "check-write", "check-shell", "check-spawn", "lint", "lane-summary")
SUMMARY_PREFIX = "Wire checks:"
ALLOW, ERROR, REFUSE = 0, 1, 2


def command_cwd() -> str:
    """The repository directory as the shell spells it. PWD keeps the
    spelling the lane variables were written with (on macOS /var, where
    getcwd() gives /private/var); it is used only when it is the same
    directory as getcwd()."""
    real = os.getcwd()
    shell = os.environ.get("PWD", "").strip()
    if shell and shell != real:
        try:
            if os.path.samefile(shell, real):
                return shell
        except OSError:
            pass
    return real


def hooks_seen() -> bool:
    """True when WIRE_HOOK_LOG already holds a line a host hook wrote. Lines
    from before the source field existed came only from hooks."""
    log_path = os.environ.get("WIRE_HOOK_LOG", "").strip()
    if not log_path:
        return False
    try:
        with open(log_path, encoding="utf-8") as fh:
            for raw in fh:
                try:
                    line = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(line, dict) and line.get("source", "hook") == "hook":
                    return True
    except OSError:
        return False
    return False


def command_entry(event: str, lane, **fields) -> dict:
    return {
        "source": "command",
        "event": event,
        "mode": "command",
        "lane": getattr(lane, "label", None),
        "invoked_by": os.environ.get("WIRE_INVOKED_BY") or None,
        **fields,
    }


def lane_start(args: list[str]) -> int:
    """Say whether this run is a lane and which rules apply, and log it."""
    command = ""
    if "--command" in args:
        at = args.index("--command")
        command = " ".join(args[at + 1:]).strip()
    cwd = command_cwd()
    env = dict(os.environ)
    declared = env.get("WIRE_INVOKED_BY", "").strip().lower() == "lane"
    enforce_off = env.get("WIRE_ENFORCE", "").strip().lower() == "false"
    lane = hooks.lane_from_env(env, cwd)
    seen = hooks_seen()
    log_set = bool(env.get("WIRE_HOOK_LOG", "").strip())
    code = ALLOW
    if not declared:
        lines = ["Not a lane (WIRE_INVOKED_BY is not lane). The lane rules do not apply."]
        outcome, why = "allow", "not a lane"
    elif enforce_off:
        lines = ["Lane, with WIRE_ENFORCE=false. The lane rules are off for this run."]
        outcome, why = "allow", "WIRE_ENFORCE=false"
    elif lane is None:
        lines = [
            "WIRE_INVOKED_BY=lane, but no lane brief file or lane variables are set",
            "(WIRE_LANE_BRIEF, or WIRE_LANE_LABEL / WIRE_LANE_OWNS). A brief in the prompt",
            "alone is not enough: the checks read the environment. Stop and report this",
            "to the orchestrator.",
        ]
        outcome, why, code = "error", "lane declared without a brief or lane variables", ERROR
    else:
        lines = [
            f"Lane: {lane.label}",
            "Owns: " + (", ".join(lane.owns) if lane.owns else "(none listed)"),
            f"State file: {lane.state_file or '(none)'}",
            "Rules: no sub-agent; write only under Owns, the state file and decisions.md;",
            "never write status.md or execution_log.md.",
            "Run check-write before each write, check-shell before a shell command that",
            "writes, and lint after writing a dbt, LookML, Cube, dbt Charts or Airflow file.",
        ]
        if lane.warehouse_spend:
            lines.append(f"Warehouse spend: {lane.warehouse_spend}")
        outcome, why = "allow", "lane rules on"
    if declared:
        lines.append("Hook log: " + (env["WIRE_HOOK_LOG"] if log_set else "not set (WIRE_HOOK_LOG), no evidence is recorded"))
        lines.append("Host hooks seen in the log: " + ("yes" if seen else "no, so these command checks are the only enforcement"))
    write_log(command_entry("laneStart", lane, tool_name="", paths=[], decision=outcome, reason=why,
                            command=command[:200], hooks_seen=seen,
                            owns=list(getattr(lane, "owns", []) or [])))
    print("\n".join(lines))
    return code


def check_write(paths: list[str]) -> int:
    cwd = command_cwd()
    lane = hooks.lane_from_env(dict(os.environ), cwd)
    if not paths:
        print("check-write needs at least one path.")
        return ERROR
    refusal = None
    for rel in paths:
        refusal = pre({"cwd": cwd, "tool_name": "Write", "tool_input": {"path": rel}}, "pre")
        if refusal:
            break
    why = (refusal or {}).get("reason") or ""
    write_log(command_entry("checkWrite", lane, tool_name="Write", paths=paths,
                            decision="deny" if refusal else "allow", reason=why[:300]))
    if refusal:
        print("Refused: " + why)
        return REFUSE
    print("Allowed: " + ", ".join(paths))
    return ALLOW


def check_shell(args: list[str]) -> int:
    """The command comes on stdin (a quoted heredoc, so the shell does not
    re-parse it), or as arguments for a command with no quoting of its own."""
    if args:
        command = " ".join(args).strip()
    else:
        command = sys.stdin.read().strip() if not sys.stdin.isatty() else ""
    if not command:
        print("check-shell needs the command on stdin or as arguments.")
        return ERROR
    cwd = command_cwd()
    lane = hooks.lane_from_env(dict(os.environ), cwd)
    refusal = pre({"cwd": cwd, "command": command}, "shell")
    why = (refusal or {}).get("reason") or ""
    write_log(command_entry("checkShell", lane, tool_name="Shell", paths=[],
                            decision="deny" if refusal else "allow", reason=why[:300],
                            command=command[:200] if refusal else ""))
    if refusal:
        print("Refused: " + why)
        return REFUSE
    print("Allowed.")
    return ALLOW


def check_spawn() -> int:
    lane = hooks.lane_from_env(dict(os.environ), command_cwd())
    refusal = pre({"cwd": command_cwd()}, "subagent")
    why = (refusal or {}).get("reason") or ""
    write_log(command_entry("checkSpawn", lane, tool_name="subagent", paths=[],
                            decision="deny" if refusal else "allow", reason=why[:300]))
    if refusal:
        print("Refused: " + why)
        return REFUSE
    print("Allowed.")
    return ALLOW


def lint_command(paths: list[str]) -> int:
    """Convention lint on written files. Findings are notes to fix, not a refusal."""
    ensure_plugin_root()
    env = dict(os.environ)
    cwd = command_cwd()
    lane = hooks.lane_from_env(env, cwd)
    off = env.get("WIRE_LINT", "").strip().lower() == "false"
    root = hooks.plugin_root(env, Path(__file__).resolve().parent)
    notes = [] if off or root is None else lint_notes(paths, cwd, env)
    outcome = "skipped" if off or root is None else "allow"
    why = "WIRE_LINT=false" if off else ("conventions not found" if root is None else "")
    write_log(command_entry("lint", lane, tool_name="lint", paths=paths, decision=outcome,
                            reason=why, lint_notes=len(notes)))
    if outcome == "skipped":
        print(f"Lint not run: {why}.")
    elif notes:
        print("\n\n".join(notes))
    else:
        print("No convention findings.")
    return ALLOW


def summarize_log(lines: list[str]) -> dict:
    """{checks, refusals, sources}: what a lane's WIRE_HOOK_LOG records."""
    checks = refusals = 0
    sources: set[str] = set()
    for raw in lines:
        try:
            entry = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(entry, dict):
            continue
        checks += 1
        if str(entry.get("decision", "")).lower() in ("deny", "refuse", "refused"):
            refusals += 1
        sources.add(str(entry.get("source") or "hook"))
    return {"checks": checks, "refusals": refusals, "sources": sorted(sources)}


def summary_line(summary: dict, when: str) -> str:
    source = " and ".join(summary["sources"]) if summary["sources"] else "none"
    return (f"{SUMMARY_PREFIX} {summary['checks']} run, {summary['refusals']} refused, "
            f"source: {source} (WIRE_HOOK_LOG, {when})")


def lane_summary(args: list[str]) -> int:
    """Decision D2 (wire#481): the orchestrator, when it consolidates a lane,
    reads the lane's WIRE_HOOK_LOG and writes one summary line into the lane's
    state file. The line is committed with the work; the raw log never is.

        grok_hooks.py lane-summary <hook-log> <state-file>

    An existing `Wire checks:` line is replaced, so running it twice leaves
    one line. Exit 1 when the state file does not exist. A lane never runs
    this: the orchestrator does, after the lane has stopped."""
    if len(args) != 2:
        print("Usage: grok_hooks.py lane-summary <hook-log> <state-file>")
        return ERROR
    if os.environ.get("WIRE_INVOKED_BY", "").strip() == "lane":
        print("Refused: a lane does not summarise its own checks; the orchestrator does at consolidation.")
        return REFUSE
    log_path, state_path = Path(args[0]), Path(args[1])
    if not state_path.is_file():
        print(f"No state file at {state_path}.")
        return ERROR
    lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines() if log_path.is_file() else []
    line = summary_line(summarize_log(lines), time.strftime("%Y-%m-%d %H:%MZ", time.gmtime()))
    text = state_path.read_text(encoding="utf-8")
    kept = [l for l in text.splitlines() if not l.startswith(SUMMARY_PREFIX)]
    body = "\n".join(kept).rstrip("\n")
    state_path.write_text((body + "\n\n" if body else "") + line + "\n", encoding="utf-8")
    print(line)
    return ALLOW


def command_main(mode: str, args: list[str]) -> int:
    if mode == "lane-summary":
        return lane_summary(args)
    if mode == "lane-start":
        return lane_start(args)
    if mode == "check-write":
        return check_write(args)
    if mode == "check-shell":
        return check_shell(args)
    if mode == "check-spawn":
        return check_spawn()
    return lint_command(args)


def main(argv: list[str]) -> int:
    mode = argv[1] if len(argv) > 1 else "pre"
    if mode in COMMAND_MODES:
        ensure_plugin_root()
        return command_main(mode, argv[2:])
    raw = sys.stdin.read() if not sys.stdin.isatty() else ""
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except ValueError:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    ensure_plugin_root()
    if mode == "post":
        decision = post(payload)
    else:
        decision = pre(payload, mode)
    log_call(mode, payload, decision)
    if decision:
        print(json.dumps(decision))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
