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


def log_call(mode: str, payload: dict, decision: dict | None) -> None:
    """One WIRE_HOOK_LOG line for this call, when the variable is set."""
    log_path = os.environ.get("WIRE_HOOK_LOG", "").strip()
    if not log_path:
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
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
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
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")
    except Exception:  # the log is evidence, never a reason to fail the call
        pass


def main(argv: list[str]) -> int:
    mode = argv[1] if len(argv) > 1 else "pre"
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
