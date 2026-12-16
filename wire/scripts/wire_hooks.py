#!/usr/bin/env python3
"""Wire lane rules and lint-on-write as Codex hooks (experimental, wire#408).

Installed at <repo>/.codex/hooks/wire_hooks.py by `codex_package.py install`
and named by <repo>/.codex/hooks.json. Standard library only; no AI call.

    python3 wire_hooks.py pre    # PreToolUse: rules 1, 3 and 6
    python3 wire_hooks.py post   # PostToolUse on apply_patch: conventions lint

Codex sends one JSON object on stdin (session_id, cwd, tool_name, tool_input,
...). The hook prints a JSON decision on stdout, or nothing to allow.

The rules are the Claude plugin's (hooks/wire/lanes.ts and lint.ts, wire#270),
restated in Python:

  rule 1  a lane may not spawn a sub-agent
  rule 3  a lane writes only under its brief's `Owns:` trees (its state file
          and decisions.md excepted)
  rule 6  a lane never writes status.md or execution_log.md under
          .wire/releases/; best effort for shell commands (a redirect, sed -i,
          tee, python3 -c)

A lane is known from the environment the Wire CLI (or an orchestrating
session) sets when it launches the lane:

  WIRE_INVOKED_BY=lane          required; anything else and every rule is off
  WIRE_LANE_BRIEF=<path>        the lane brief file (template in
                                specs/utils/director_operating_model.md); or
  WIRE_LANE_LABEL, WIRE_LANE_OWNS (':'-separated), WIRE_LANE_STATE_FILE
  WIRE_LANE_WAREHOUSE_SPEND      the release's budget (none refuses warehouse
                                 MCP calls that run SQL: BigQuery execute_sql,
                                 Snowflake sql_exec)
  WIRE_ENFORCE=false            turns the rules off
  WIRE_LINT=false               turns the lint off
  WIRE_PLUGIN_ROOT=<path>       where scripts/lint_conventions.py and
                                conventions/ are; else .codex/hooks/wire_plugin_root.txt
  WIRE_HOOK_LOG=<path>          append one JSON line per call (event, tool
                                name, decision) for debugging; off when unset

Codex's own tool names are not fixed in its documentation, so the shell and
patch tools are matched by name or by content (a patch starts with
`*** Begin Patch`). The open test matrix is spike 6 of wire#408.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

SHELL_TOOLS = {"bash", "shell", "local_shell", "exec_command", "shell_command", "container.exec"}
PATCH_TOOLS = {"apply_patch"}
SPAWN_TOOLS = {"agent", "spawn_agent", "task", "subagent"}
RECORD_RE = re.compile(r"/\.wire/releases/[^/]+/(status\.md|execution_log\.md)$")
BASH_RECORD_RE = re.compile(r"\.wire/releases/[^\s'\"]*/(status\.md|execution_log\.md)")
BASH_WRITE_RES = (
    re.compile(r"(^|[^<>])>{1,2}\s*[^\s&|]"),
    re.compile(r"\bsed\s+(-[a-zA-Z]*i|--in-place)"),
    re.compile(r"\btee\b"),
    re.compile(r"\bpython3?\s+-c\b"),
)
REDIRECT_TARGET_RE = re.compile(r"(?:^|[^<>])>{1,2}\s*([^\s&|;)]+)")
TEE_TARGET_RE = re.compile(r"\btee\b((?:\s+-[a-zA-Z]+)*)((?:\s+[^\s&|;)<>-][^\s&|;)<>]*)+)")
SCRATCH_PREFIXES = ("/dev/", "/tmp/", "/private/tmp/", "/var/folders/")
PATCH_FILE_RE = re.compile(r"^\*\*\* (Add|Update|Delete) File: (.+?)\s*$", re.M)
PATCH_MOVE_RE = re.compile(r"^\*\*\* Move to: (.+?)\s*$", re.M)
BRIEF_FIELD_RE = re.compile(
    r"^\s*(Lane|Release|Tasks?|Owns|State file|Resume|Budget|Flat|Status|Report|Inputs|Context file)\s*:\s*(.*)$"
)


@dataclass
class Lane:
    label: str
    owns: list[str] = field(default_factory=list)
    state_file: str | None = None
    release: str | None = None
    missing: list[str] = field(default_factory=list)
    warehouse_spend: str | None = None


# ---------------------------------------------------------------- paths

def normalise(p: str) -> str:
    """Without a trailing slash, `./` segments removed. Not a realpath."""
    out = re.sub(r"/\./", "/", p.replace("\\", "/"))
    out = re.sub(r"/+", "/", out)
    if len(out) > 1 and out.endswith("/"):
        out = out[:-1]
    return out


def absolute(p: str, cwd: str) -> str:
    return normalise(p if p.startswith("/") else f"{cwd}/{p}")


def is_under(path: str, directory: str) -> bool:
    a, d = normalise(path), normalise(directory)
    return a == d or a.startswith(d + "/")


def is_record_file(path: str) -> bool:
    return bool(RECORD_RE.search(normalise(path)))


def bash_writes_record(command: str) -> bool:
    """Rule 6 for shell, best effort: a redirect or tee whose target is
    status.md or execution_log.md under .wire/releases/, or `sed -i`, or
    `python3 -c`, naming one. A read with `2>/dev/null` is not a write:
    the stderr redirect's target is scratch (seen live: a lane refused for
    `cat status.md 2>/dev/null`)."""
    c = command or ""
    if not BASH_RECORD_RE.search(c):
        return False
    if any(is_record_file("/" + t.lstrip("./")) or RECORD_RE.search("/" + t) for t in shell_write_targets(c)):
        return True
    return bool(re.search(r"\bsed\s+(-[a-zA-Z]*i|--in-place)", c) or re.search(r"\bpython3?\s+-c\b", c))


def patch_files(patch: str) -> list[str]:
    """Every path a Codex apply_patch text adds, updates, deletes or moves to."""
    files = [m.group(2) for m in PATCH_FILE_RE.finditer(patch or "")]
    files += [m.group(1) for m in PATCH_MOVE_RE.finditer(patch or "")]
    return files


HEREDOC_RE = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1[^\n]*\n")


def strip_heredocs(command: str) -> str:
    """The command without its heredoc bodies: `cat > f <<'EOF' ... EOF`
    keeps `cat > f <<'EOF'` and drops the lines up to the terminator. A body
    full of markdown quotes or `->` must never read as a redirect."""
    text = command or ""
    out = []
    pos = 0
    while True:
        m = HEREDOC_RE.search(text, pos)
        if not m:
            out.append(text[pos:])
            break
        out.append(text[pos:m.end()])
        word = m.group(2)
        end = re.search(rf"^\s*{re.escape(word)}\s*$", text[m.end():], re.M)
        pos = m.end() + (end.end() if end else len(text) - m.end())
    return "".join(out)


def shell_write_targets(command: str) -> list[str]:
    """Best effort (rule 3 for shell): the files a command writes by redirect
    or `tee`. Heredoc bodies and quoted strings are not scanned, so a `>`
    inside the text a command writes is not a redirect. Scratch targets
    (/dev/null, /tmp, the macOS temp folders) are not reported. Not a shell
    parser: `cp`, `mv`, `sed -i` and programs that write their own files are
    not seen."""
    c = strip_heredocs(command)
    targets = []
    try:
        import shlex
        tokens = shlex.split(c, posix=True)
    except ValueError:
        tokens = None
    if tokens is not None:
        i = 0
        while i < len(tokens):
            t = tokens[i]
            m = re.match(r"^(?:\d?>>?|&>)(.*)$", t)
            if m and not re.match(r"^\d?>>?&\d$", t):
                rest = m.group(1)
                if rest.startswith("&"):
                    i += 1
                    continue
                if rest:
                    targets.append(rest)
                elif i + 1 < len(tokens):
                    targets.append(tokens[i + 1])
                    i += 1
            elif t == "tee":
                j = i + 1
                while j < len(tokens) and tokens[j].startswith("-"):
                    j += 1
                while j < len(tokens) and not re.match(r"^[|;&<>]", tokens[j]):
                    targets.append(tokens[j])
                    j += 1
                i = j - 1
            i += 1
    else:
        targets = [m.group(1) for m in REDIRECT_TARGET_RE.finditer(c)]
        for m in TEE_TARGET_RE.finditer(c):
            targets += m.group(2).split()
    out = []
    for t in targets:
        t = t.strip("'\"")
        if not t or t.startswith("&") or t.startswith("$") or t.startswith(SCRATCH_PREFIXES):
            continue
        out.append(t)
    return out


# ---------------------------------------------------------------- the lane

def parse_lane_brief(text: str) -> Lane | None:
    """The lane brief in a prompt or file, or None when the text is not one.

    Mirrors lanes.ts parseLaneBrief: a `Lane:` line and at least one of
    `Owns:`, `State file:` or `Resume:`.
    """
    fields: dict[str, list[str]] = {}
    current: str | None = None
    for raw in (text or "").split("\n"):
        m = BRIEF_FIELD_RE.match(raw)
        if m:
            current = "Tasks" if m.group(1) == "Task" else m.group(1)
            fields.setdefault(current, []).append(m.group(2).strip())
            continue
        if current and re.match(r"^\s{2,}\S", raw) and not re.match(r"^\s*-\s*\S+:", raw):
            fields.setdefault(current, []).append(raw.strip())
        elif raw.strip() == "":
            current = None
    label = (fields.get("Lane") or [None])[0]
    if not label or not any(k in fields for k in ("Owns", "State file", "Resume")):
        return None
    owns: list[str] = []
    for value in fields.get("Owns", []):
        for token in re.split(r"[,\s]+", value):
            token = re.sub(r"[.;]+$", "", token.strip())
            looks_like_path = bool(re.search(r"[/.]", token))  # before the trailing slash goes
            part = re.sub(r"/+$", "", token)
            if part and not re.match(r"^(nothing|else|—|-)$", part, re.I) and looks_like_path:
                owns.append(part)
    missing = [k for k in ("Owns", "State file", "Resume") if not any(v for v in fields.get(k, []))]
    if not owns and "Owns" not in missing:
        missing.append("Owns")
    state = (fields.get("State file") or [""])[0].split()
    release = (fields.get("Release") or [""])[0].split()
    return Lane(
        label=label,
        owns=owns,
        state_file=state[0] if state else None,
        release=release[0] if release else None,
        missing=missing,
    )


WAREHOUSE_SPEND_RE = re.compile(r"warehouse_spend:\s*([A-Za-z_]+(?::[0-9.]+)?)")


def warehouse_spend_of(env: dict[str, str], brief_text: str) -> str | None:
    """The lane's warehouse_spend budget: WIRE_LANE_WAREHOUSE_SPEND, else the brief's Budget line."""
    named = (env.get("WIRE_LANE_WAREHOUSE_SPEND") or "").strip()
    if named:
        return named
    m = WAREHOUSE_SPEND_RE.search(brief_text or "")
    return m.group(1) if m else None


def is_warehouse_write_tool(tool_name: str) -> bool:
    """A warehouse MCP tool that runs SQL and may bill: BigQuery execute_sql (not
    execute_sql_readonly), Snowflake sql_exec. Mirrors lanes.ts isWarehouseWriteTool;
    Codex names MCP tools mcp__<server>__<tool>, as Claude Code does."""
    t = tool_name or ""
    if not t.startswith("mcp__"):
        return False
    if re.search(r"bigquery", t, re.I) and t.endswith("__execute_sql"):
        return True
    return bool(re.search(r"snowflake", t, re.I)) and t.endswith("__sql_exec")


def lane_from_env(env: dict[str, str], cwd: str) -> Lane | None:
    """The lane this process runs as, from the environment the launcher set."""
    if env.get("WIRE_INVOKED_BY", "").strip().lower() != "lane":
        return None
    if env.get("WIRE_ENFORCE", "").strip().lower() == "false":
        return None
    lane: Lane | None = None
    brief_text = ""
    brief_path = env.get("WIRE_LANE_BRIEF")
    if brief_path:
        try:
            brief_text = Path(brief_path).read_text(encoding="utf-8")
            lane = parse_lane_brief(brief_text)
        except OSError:
            lane = None
    if lane is None:
        label = env.get("WIRE_LANE_LABEL", "").strip()
        owns = [o for o in env.get("WIRE_LANE_OWNS", "").split(":") if o.strip()]
        if not label and not owns:
            return None
        lane = Lane(label=label or "lane", owns=owns, state_file=env.get("WIRE_LANE_STATE_FILE") or None)
    lane.warehouse_spend = warehouse_spend_of(env, brief_text)
    lane.owns = [absolute(o, cwd) for o in lane.owns]
    if lane.state_file:
        lane.state_file = absolute(lane.state_file, cwd)
    return lane


# ---------------------------------------------------------------- refusals

def refusal_flat(label: str) -> str:
    return (f'Wire rule 1 (flat lanes): lane "{label}" may not spawn a sub-agent. '
            "Report that the work is bigger than one lane; the orchestrator splits it.")


def refusal_outside(label: str, path: str, owns: list[str]) -> str:
    where = ", ".join(owns) if owns else "its owned directories"
    return (f'Wire rule 3 (tree ownership): lane "{label}" may write only under {where}; '
            f"{path} is outside them. Record the need in your state file and report it.")


def refusal_record(label: str, path: str, state_file: str | None) -> str:
    sf = f" ({state_file})" if state_file else ""
    return (f'Wire rule 6 (single writer): lane "{label}" may not write {path}. '
            f"The orchestrating session writes status.md and execution_log.md from your state file{sf}.")


# The spend ledger (mirrors wire_cli/budget.py and the Wire mod): one JSON line per
# warehouse call, in the main repository's .wire/releases/<release>/lanes/_spend.jsonl.
USD_PER_TIB = 6.25
BYTES_RE = re.compile(r'"?(?:totalBytesProcessed|totalBytesBilled|total_bytes_processed|bytes_billed|bytes_processed|bytes_scanned)"?\s*[:=]\s*"?(\d+)')


def cap_of(warehouse_spend: str | None) -> float | None:
    m = re.match(r"^\s*cap:\s*\$?([0-9]+(?:\.[0-9]+)?)\s*$", str(warehouse_spend or ""))
    return float(m.group(1)) if m else None


def ledger_usd(path: str | None) -> float:
    total = 0.0
    try:
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            try:
                total += float(json.loads(line).get("usd") or 0)
            except ValueError:
                continue
    except (OSError, TypeError):
        return 0.0
    return round(total, 4)


def record_spend(path: str | None, lane: str, tool: str, response_text: str) -> int:
    if not path:
        return 0
    nums = [int(n) for n in BYTES_RE.findall(response_text or "")]
    n = max(nums) if nums else 0
    row = {"lane": lane, "tool": tool, "bytes": n, "usd": round(n / 2 ** 40 * USD_PER_TIB, 4),
           "timestamp": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")}
    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")
    except OSError:
        pass
    return n


def refusal_cap(usd: float, cap: float, release: str) -> str:
    return (f"budget-blocked: warehouse spend for {release} is ${usd:.2f}, past cap:{cap:g}. "
            "A parked decision (kind budget) is raised in status.md; no further warehouse call runs until the director rules.")


DBT_WAREHOUSE_RE = re.compile(r"(^|[\s;&|])dbt\s+(?:--[^\s]+\s+)*(build|run|snapshot|seed|test)\b")


def is_dbt_warehouse_run(command: str) -> bool:
    """`dbt build|run|snapshot|seed|test` in a shell command (mirrors lanes.ts isDbtWarehouseRun)."""
    return bool(DBT_WAREHOUSE_RE.search(command or ""))


def refusal_warehouse_none(label: str, tool: str) -> str:
    return (f'budget-blocked: warehouse_spend: none. Lane "{label}" may not run {tool}. '
            "Change the budget in status.md, or report it as budget-blocked.")


def deny(reason: str) -> dict:
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                   "permissionDecision": "deny",
                                   "permissionDecisionReason": reason}}


def tool_kind(tool_name: str, tool_input: dict) -> str:
    name = (tool_name or "").strip().lower()
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if name in PATCH_TOOLS or (isinstance(command, str) and command.lstrip().startswith("*** Begin Patch")):
        return "patch"
    if name in SPAWN_TOOLS or name.endswith("spawn_agent"):
        return "spawn"
    if name in SHELL_TOOLS:
        return "shell"
    return "other"


def allowed_exception(lane: Lane, path: str) -> bool:
    """The state file and decisions.md are writable from any lane."""
    if lane.state_file and normalise(path) == lane.state_file:
        return True
    return normalise(path).endswith("/decisions.md") and "/.wire/" in normalise(path)


def pre_decision(payload: dict, lane: Lane | None) -> dict | None:
    """The PreToolUse decision, or None to allow. Pure: no I/O."""
    if lane is None:
        return None
    tool_input = payload.get("tool_input") or {}
    tool_name = payload.get("tool_name", "") or ""
    if lane.warehouse_spend == "none" and is_warehouse_write_tool(tool_name):
        return deny(refusal_warehouse_none(lane.label, tool_name))
    cap = cap_of(lane.warehouse_spend)
    if cap is not None and is_warehouse_write_tool(tool_name):
        usd = ledger_usd(os.environ.get("WIRE_SPEND_LEDGER"))
        if usd > cap:
            return deny(refusal_cap(usd, cap, lane.release or os.environ.get("WIRE_LANE_RELEASE", "the release")))
    kind = tool_kind(tool_name, tool_input)
    cwd = payload.get("cwd") or os.getcwd()
    if kind == "spawn":
        return deny(refusal_flat(lane.label))
    if kind == "patch":
        for rel in patch_files(tool_input.get("command", "") if isinstance(tool_input, dict) else ""):
            path = absolute(rel, cwd)
            if is_record_file(path):
                return deny(refusal_record(lane.label, rel, lane.state_file))
            if allowed_exception(lane, path):
                continue
            if lane.owns and not any(is_under(path, o) for o in lane.owns):
                return deny(refusal_outside(lane.label, rel, lane.owns))
        return None
    if kind == "shell":
        command = tool_input.get("command", "") if isinstance(tool_input, dict) else ""
        if isinstance(command, list):
            command = " ".join(str(c) for c in command)
        if is_dbt_warehouse_run(command):
            if lane.warehouse_spend == "none":
                return deny(refusal_warehouse_none(lane.label, "dbt against the warehouse"))
            cap = cap_of(lane.warehouse_spend)
            if cap is not None:
                # under a cap, dbt goes through Wire's dbt tool, which measures what it bills
                return deny(f'Wire budget: lane "{lane.label}" runs under cap:{cap:g}; run dbt through the wire '
                            "MCP server's dbt tool, which records the spend, not in the shell.")
        if bash_writes_record(command):
            m = BASH_RECORD_RE.search(command)
            return deny(refusal_record(lane.label, m.group(0) if m else "the release record", lane.state_file))
        if lane.owns:
            for rel in shell_write_targets(command):
                path = absolute(rel, cwd)
                if allowed_exception(lane, path):
                    continue
                if not any(is_under(path, o) for o in lane.owns):
                    return deny(refusal_outside(lane.label, rel, lane.owns))
    return None


# ---------------------------------------------------------------- lint on write

CUBE_RE = re.compile(r"\bcube\s*\(|^\s*cubes:\s*$", re.M)


def domain_of(path: str, text: str | None) -> str | None:
    """The convention domain a written file belongs to (lint.ts domainOf)."""
    p = path.replace("\\", "/")
    if re.search(r"\.lkml$", p):
        return "lookml"
    if re.search(r"(^|/)charts/.*\.ya?ml$", p):
        return "dbtcharts"
    if re.search(r"(^|/)(model|schema)/.*\.(js|ya?ml)$", p) and CUBE_RE.search(text or ""):
        return "cube"
    if re.search(r"(^|/)models/.*\.(sql|ya?ml)$", p):
        return "dbt"
    if re.search(r"(^|/)dags/.*\.(py|ya?ml)$", p):
        return "airflow"
    return None


def findings_note(domain: str, file: str, findings: list[dict]) -> str:
    shown = findings[:20]
    lines = [f"Wire conventions ({domain}): {len(findings)} finding{'' if len(findings) == 1 else 's'} in {file}. "
             "Fix them in this turn; the checker's result is ground truth for the rules it covers."]
    for f in shown:
        line = f" line {f['line']}" if f.get("line") else ""
        lines.append(f"- [{f.get('rule', '?')}] {f.get('severity', '')}{line}: {f.get('message', '')}")
    if len(findings) > len(shown):
        lines.append(f"- ({len(findings) - len(shown)} more)")
    return "\n".join(lines)


def plugin_root(env: dict[str, str], hook_dir: Path) -> Path | None:
    root = env.get("WIRE_PLUGIN_ROOT")
    if root and Path(root).is_dir():
        return Path(root)
    marker = hook_dir / "wire_plugin_root.txt"
    try:
        text = marker.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return Path(text) if text and Path(text).is_dir() else None


def convention_file(domain: str, root: Path, cwd: str) -> Path | None:
    override = Path(cwd) / ".wire" / "conventions" / f"{domain}.yml"
    if override.is_file():
        return override
    bundled = root / "conventions" / f"{domain}.yml"
    return bundled if bundled.is_file() else None


def lint_file(path: str, domain: str, root: Path, cwd: str) -> list[dict]:
    """The checker's findings for one file, or [] when it cannot run."""
    script = root / "scripts" / "lint_conventions.py"
    convention = convention_file(domain, root, cwd)
    if not script.is_file() or convention is None:
        return []
    try:
        proc = subprocess.run(
            [sys.executable, str(script), "--domain", domain, "--convention", str(convention),
             "--path", path, "--format", "json"],
            capture_output=True, text=True, timeout=50, cwd=cwd)
        report = json.loads(proc.stdout or "{}")
    except (OSError, subprocess.SubprocessError, ValueError):
        return []
    base = os.path.basename(path)
    return [f for f in report.get("findings", []) if isinstance(f, dict)
            and isinstance(f.get("file"), str)
            and (f["file"] == path or f["file"].endswith("/" + base) or f["file"] == base)]


def post_decision(payload: dict, env: dict[str, str], hook_dir: Path) -> dict | None:
    """The PostToolUse feedback for a patch or a shell command that wrote files, or None.
    A lane's warehouse call is also recorded in the spend ledger here."""
    tool_name = payload.get("tool_name", "") or ""
    if env.get("WIRE_INVOKED_BY", "").strip().lower() == "lane" and is_warehouse_write_tool(tool_name):
        response = payload.get("tool_response")
        record_spend(env.get("WIRE_SPEND_LEDGER"), env.get("WIRE_LANE_LABEL", "lane"), tool_name,
                     response if isinstance(response, str) else json.dumps(response))
        return None
    if env.get("WIRE_LINT", "").strip().lower() == "false":
        return None
    tool_input = payload.get("tool_input") or {}
    kind = tool_kind(payload.get("tool_name", ""), tool_input)
    if kind not in ("patch", "shell"):
        return None
    cwd = payload.get("cwd") or os.getcwd()
    root = plugin_root(env, hook_dir)
    if root is None:
        return None
    notes = []
    command = tool_input.get("command", "") if isinstance(tool_input, dict) else ""
    if isinstance(command, list):
        command = " ".join(str(c) for c in command)
    written = patch_files(command) if kind == "patch" else shell_write_targets(command)
    for rel in written:
        path = absolute(rel, cwd)
        if not Path(path).is_file():
            continue
        try:
            text = Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        domain = domain_of(path, text)
        if domain is None:
            continue
        findings = lint_file(path, domain, root, cwd)
        if findings:
            notes.append(findings_note(domain, rel, findings))
    if not notes:
        return None
    return {"decision": "block", "reason": "\n\n".join(notes)}


# ---------------------------------------------------------------- entry point

def main(argv: list[str]) -> int:
    mode = argv[1] if len(argv) > 1 else "pre"
    raw = sys.stdin.read() if not sys.stdin.isatty() else ""
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except ValueError:
        payload = {}
    env = dict(os.environ)
    cwd = payload.get("cwd") or os.getcwd()
    hook_dir = Path(__file__).resolve().parent
    if mode == "post":
        decision = post_decision(payload, env, hook_dir)
    else:
        decision = pre_decision(payload, lane_from_env(env, cwd))
    log_path = env.get("WIRE_HOOK_LOG")
    if log_path:
        try:
            with open(log_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({
                    "event": payload.get("hook_event_name") or mode,
                    "tool_name": payload.get("tool_name"),
                    "input_keys": sorted((payload.get("tool_input") or {}).keys()) if isinstance(payload.get("tool_input"), dict) else None,
                    "decision": "deny" if decision and "hookSpecificOutput" in decision else ("block" if decision else "allow"),
                    "reason": ((decision or {}).get("hookSpecificOutput", {}).get("permissionDecisionReason")
                               or (decision or {}).get("reason") or "")[:300],
                    "command": (str((payload.get("tool_input") or {}).get("command", ""))[:200]
                                if decision else ""),
                }) + "\n")
        except OSError:
            pass
    if decision:
        print(json.dumps(decision))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
