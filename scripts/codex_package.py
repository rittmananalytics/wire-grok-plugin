#!/usr/bin/env python3
"""Deterministic pieces of the Codex plugin build (experimental, wire#408).

No AI call, standard library only. Called by wire/scripts/build-packages.sh
and by wire/tests/codex/validate_codex_packaging.py.

    codex_package.py agents   --src wire/agents --out <dir>
        One Codex custom-agent TOML per wire/agents/<id>/AGENT.md: name,
        description and sandbox_mode from the front matter, the body as
        developer_instructions with a short lane preamble. No `model` field:
        the Wire CLI chooses the model from model-routing.yaml (wire#316).

    codex_package.py commands --out <file>  < COMMANDS lines
        The command catalogue for the $wire dispatcher skill from the build
        script's COMMANDS array (`name|spec|description|arguments|telemetry`,
        one per line on stdin), as JSON.

    codex_package.py check <plugin-dir>
        Structural checks on a built plugin directory. Exit 1 on findings.

    codex_package.py install <plugin-dir> <repo> [--force]
        Copy the plugin to <repo>/.wire/codex-plugin/ and the install set into
        <repo>; never overwrite a file that differs without --force.
"""

from __future__ import annotations

import argparse
import filecmp
import json
import re
import shutil
import sys
from pathlib import Path

AUTHORING_SKILLS = ("dbt-development", "lookml-content-authoring", "cube")
INSTALL_FILES = (
    ".codex/hooks.json",
    ".codex/hooks/wire_hooks.py",
    ".codex/config.toml",
    ".agents/plugins/marketplace.json",
    "AGENTS.md",
)
SKILLS_LIST_BUDGET_CHARS = 8000  # Codex's skills-list budget when the window size is unknown
# Spelled in two parts so the shipped copy of this script does not itself carry the
# placeholder (wire/tests/schema/validate_telemetry_version.py scans wire/dist for it).
VERSION_PLACEHOLDER = "__WIRE_" + "VERSION__"


# ---------------------------------------------------------------- front matter

def split_front_matter(text: str) -> tuple[dict, str]:
    """A small reader for the AGENT.md front matter: scalars, lists and one
    level of nested keys. Enough for agent_id, description, skills and
    mcp_requirements; not a YAML parser."""
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        return {}, text
    try:
        end = lines.index("---", 1)
    except ValueError:
        return {}, text
    data: dict = {}
    current_key: str | None = None
    current_list: list | None = None
    for raw in lines[1:end]:
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip())
        stripped = raw.strip()
        if indent == 0 and ":" in stripped:
            key, _, value = stripped.partition(":")
            value = value.split("  #", 1)[0].strip()
            current_key = key.strip()
            if value == "":
                current_list = []
                data[current_key] = current_list
            else:
                if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                    value = value[1:-1]
                data[current_key] = value
                current_list = None
        elif stripped.startswith("- ") and current_list is not None:
            item = stripped[2:].split("  #", 1)[0].strip().strip("\"'")
            current_list.append(item)
        elif indent > 0 and ":" in stripped and current_key:
            # nested mapping under current_key: keep as a list of "k: v" strings
            if not isinstance(data.get(current_key), list):
                data[current_key] = []
            data[current_key].append(stripped)
            current_list = data[current_key]
    return data, "\n".join(lines[end + 1:])


# ---------------------------------------------------------------- agents

def toml_basic(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ") + '"'


def toml_multiline(s: str) -> str:
    body = s.replace("\\", "\\\\").replace('"""', '""\\"')
    if body.endswith('"'):
        body += "\n"
    return '"""\n' + body + '"""'


def agent_toml(agent_md: str, source_rel: str) -> tuple[str, str]:
    """(agent name, TOML text) for one AGENT.md."""
    meta, body = split_front_matter(agent_md)
    name = str(meta.get("agent_id") or Path(source_rel).parent.name)
    if not re.match(r"^[a-z0-9][a-z0-9_-]*$", name):
        raise ValueError(f"{source_rel}: agent_id {name!r} is not a Codex agent name")
    description = str(meta.get("description") or f"Wire lane agent {name}").strip()
    skills = [s for s in meta.get("skills", []) if isinstance(s, str)]
    mcp = [m.split("#", 1)[0].strip() for m in meta.get("mcp_requirements", []) if isinstance(m, str)]
    preamble = [
        f"You are the Wire lane agent `{name}`, running on Codex (experimental).",
        "You run as a lane under the Wire CLI or an orchestrating session: one scoped task,",
        "in your own tree, reported once. Rules you keep (specs/utils/director_operating_model.md):",
        "flat (never start a sub-agent), tree ownership (write only under the directories",
        "your brief's Owns: line lists, plus your state file and decisions.md), single writer",
        "(never write status.md or execution_log.md; the orchestrator writes them from your",
        "state file). Run Wire commands through the $wire skill.",
    ]
    if skills:
        preamble.append("Skills to apply: " + ", ".join(f"${s}" for s in skills) + ".")
    if mcp:
        preamble.append("MCP servers you expect: " + ", ".join(mcp) + " (follow the command's own path when one is absent).")
    instructions = "\n".join(preamble) + "\n\n" + body.strip() + "\n"
    text = "\n".join([
        f"# Generated by wire/scripts/codex_package.py from {source_rel}. Do not edit; edit the AGENT.md.",
        f"name = {toml_basic(name)}",
        f"description = {toml_basic(description)}",
        'sandbox_mode = "workspace-write"',
        f"developer_instructions = {toml_multiline(instructions)}",
        "",
    ])
    return name, text


def build_agents(src: Path, out: Path) -> list[str]:
    out.mkdir(parents=True, exist_ok=True)
    names = []
    for agent_md in sorted(src.glob("*/AGENT.md")):
        rel = f"wire/agents/{agent_md.parent.name}/AGENT.md"
        name, text = agent_toml(agent_md.read_text(encoding="utf-8"), rel)
        (out / f"{name}.toml").write_text(text, encoding="utf-8")
        names.append(name)
    return names


# ---------------------------------------------------------------- commands

def command_name(spec_name: str) -> str:
    return spec_name.replace("/", "-").replace(":", "-")


def commands_catalogue(lines: list[str]) -> list[dict]:
    entries = []
    for raw in lines:
        line = raw.strip().strip('"')
        if not line or line.startswith("#"):
            continue
        parts = line.split("|")
        if len(parts) < 3:
            continue
        name, spec, description = parts[0], parts[1], parts[2]
        arguments = parts[3] if len(parts) > 3 else ""
        telemetry = parts[4].strip().lower() == "yes" if len(parts) > 4 else False
        entries.append({
            "command": command_name(name),
            "spec": spec,
            "description": description,
            "arguments": arguments,
            "telemetry": telemetry,
        })
    return entries


# ---------------------------------------------------------------- check

def minimal_toml(text: str) -> dict:
    """Reads the TOML subset this script writes: `key = "..."` and
    `key = \"\"\"...\"\"\"`. Enough to check the generated agents without a
    TOML library (CI's Python has tomllib; a developer's may not)."""
    data: dict = {}
    i = 0
    lines = text.split("\n")
    while i < len(lines):
        line = lines[i]
        m = re.match(r'^([A-Za-z0-9_-]+)\s*=\s*"""$', line)
        if m:
            key = m.group(1)
            buf = []
            i += 1
            while i < len(lines) and lines[i] != '"""':
                buf.append(lines[i])
                i += 1
            data[key] = "\n".join(buf)
        else:
            m = re.match(r'^([A-Za-z0-9_-]+)\s*=\s*"(.*)"$', line)
            if m:
                data[m.group(1)] = m.group(2)
        i += 1
    return data


def check_plugin(plugin: Path, expected_version: str | None = None,
                 expected_commands: int | None = None, agents_src: Path | None = None) -> list[str]:
    problems: list[str] = []

    def need(rel: str) -> Path:
        p = plugin / rel
        if not p.exists():
            problems.append(f"missing {rel}")
        return p

    for rel in ("plugin.json", ".codex-plugin/plugin.json", "skills/wire/SKILL.md",
                "skills/wire/references/commands.json", "specs", "TEMPLATES", "scripts",
                "conventions", "release-types", "README.md", "LICENSE", "install/.codex/agents"):
        need(rel)
    for rel in INSTALL_FILES:
        need(f"install/{rel}")
    for skill in AUTHORING_SKILLS:
        need(f"skills/{skill}/SKILL.md")

    for rel in ("plugin.json", ".codex-plugin/plugin.json"):
        p = plugin / rel
        if p.exists():
            try:
                manifest = json.loads(p.read_text(encoding="utf-8"))
            except ValueError as exc:
                problems.append(f"{rel}: not JSON ({exc})")
                continue
            if manifest.get("name") != "wire":
                problems.append(f"{rel}: name is {manifest.get('name')!r}, expected 'wire'")
            if expected_version and manifest.get("version") != expected_version:
                problems.append(f"{rel}: version {manifest.get('version')!r}, expected {expected_version!r}")

    for rel in ("skills/wire/SKILL.md", "install/AGENTS.md", "README.md", "plugin.json"):
        p = plugin / rel
        if p.exists():
            text = p.read_text(encoding="utf-8")
            if VERSION_PLACEHOLDER in text:
                problems.append(f"{rel}: ships the raw {VERSION_PLACEHOLDER} placeholder")
            if "${CLAUDE_PLUGIN_ROOT}/" in text:
                problems.append(f"{rel}: reads a path under ${{CLAUDE_PLUGIN_ROOT}}, which Codex has no value for")

    catalogue = plugin / "skills/wire/references/commands.json"
    if catalogue.exists():
        try:
            entries = json.loads(catalogue.read_text(encoding="utf-8"))
        except ValueError as exc:
            entries = []
            problems.append(f"commands.json: not JSON ({exc})")
        if expected_commands is not None and len(entries) != expected_commands:
            problems.append(f"commands.json: {len(entries)} entries, the build script lists {expected_commands}")
        for e in entries:
            spec = plugin / "specs" / f"{e.get('spec', '')}.md"
            if not spec.is_file():
                problems.append(f"commands.json: {e.get('command')} names specs/{e.get('spec')}.md, which is not shipped")
        names = [e.get("command") for e in entries]
        if len(names) != len(set(names)):
            problems.append("commands.json: duplicate command names")

    # Skills list budget: every shipped SKILL.md description, summed.
    total = 0
    for skill_md in plugin.glob("skills/*/SKILL.md"):
        m = re.search(r"^description:\s*(.*)$", skill_md.read_text(encoding="utf-8"), re.M)
        total += len(m.group(1)) if m else 0
    if total > SKILLS_LIST_BUDGET_CHARS:
        problems.append(f"skill descriptions total {total} chars, over the {SKILLS_LIST_BUDGET_CHARS} list budget")

    agents_dir = plugin / "install/.codex/agents"
    if agents_dir.is_dir():
        tomls = sorted(agents_dir.glob("*.toml"))
        if agents_src is not None:
            expected = sorted(p.parent.name for p in agents_src.glob("*/AGENT.md"))
            got = sorted(t.stem for t in tomls)
            if got != expected:
                problems.append(f"agents: built {got}, sources {expected}")
        for t in tomls:
            data = minimal_toml(t.read_text(encoding="utf-8"))
            if data.get("name") != t.stem:
                problems.append(f"{t.name}: name {data.get('name')!r} does not match the file name")
            for key in ("description", "developer_instructions", "sandbox_mode"):
                if not data.get(key):
                    problems.append(f"{t.name}: no {key}")
            if "model" in data:
                problems.append(f"{t.name}: carries a model; model-routing.yaml is the only source (wire#316)")

    hooks = plugin / "install/.codex/hooks.json"
    if hooks.exists():
        try:
            cfg = json.loads(hooks.read_text(encoding="utf-8"))
            events = cfg.get("hooks", {})
            if "PreToolUse" not in events or "PostToolUse" not in events:
                problems.append("hooks.json: needs PreToolUse and PostToolUse")
            for event, groups in events.items():
                for g in groups:
                    for h in g.get("hooks", []):
                        if "wire_hooks.py" not in h.get("command", ""):
                            problems.append(f"hooks.json: {event} handler does not run wire_hooks.py")
                        if h.get("async"):
                            problems.append(f"hooks.json: {event} handler is async and cannot refuse")
        except ValueError as exc:
            problems.append(f"hooks.json: not JSON ({exc})")

    lint = plugin / "scripts/lint_conventions.py"
    if not lint.is_file():
        problems.append("scripts/lint_conventions.py is not shipped; the lint hook needs it")
    return problems


# ---------------------------------------------------------------- install

def install(plugin: Path, repo: Path, force: bool = False) -> list[str]:
    """Copy the plugin and the install set into a client repository.
    Returns the files written. Raises FileExistsError on a differing file
    without force."""
    written: list[str] = []
    hooks_before = (repo / ".codex" / "hooks.json")
    hooks_changed = hooks_before.exists() and not filecmp.cmp(plugin / "install" / ".codex" / "hooks.json", hooks_before, shallow=False)
    dest_plugin = repo / ".wire" / "codex-plugin"
    if dest_plugin.exists():
        shutil.rmtree(dest_plugin)
    shutil.copytree(plugin, dest_plugin, ignore=shutil.ignore_patterns("install"))
    written.append(str(dest_plugin.relative_to(repo)))
    src_install = plugin / "install"
    for rel in list(INSTALL_FILES) + sorted(
            str(p.relative_to(src_install)) for p in (src_install / ".codex/agents").glob("*.toml")):
        src = src_install / rel
        dst = repo / rel
        if dst.exists() and not filecmp.cmp(src, dst, shallow=False) and not force:
            raise FileExistsError(f"{rel} exists and differs; pass --force to replace it")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        written.append(rel)
    marker = repo / ".codex" / "hooks" / "wire_plugin_root.txt"
    marker.write_text(str(dest_plugin.resolve()) + "\n", encoding="utf-8")
    written.append(str(marker.relative_to(repo)))
    if hooks_changed:
        # Codex trusts each hook entry by its content (seen live on 0.166.0): a changed
        # entry is silent until /hooks approves it again. A changed script keeps its trust.
        written.append("NOTE: .codex/hooks.json changed; trust the Wire hooks again in Codex with /hooks")
    return written


# ---------------------------------------------------------------- the framework in wire-agent

BUNDLED_MARKETPLACE = "wire-bundled"
REPO_COPY = (".wire/codex-plugin", ".agents/plugins/marketplace.json")


def bundle_marketplace() -> dict:
    """The marketplace file at the root of the framework wire-agent carries
    (build-agent.sh): the folder itself is the plugin, so the unpacked folder can
    be registered as a local marketplace in the agent's home."""
    return {
        "name": BUNDLED_MARKETPLACE,
        "interface": {"displayName": "Wire (experimental, carried by wire-agent)"},
        "plugins": [{
            "name": "wire",
            "source": {"source": "local", "path": "./"},
            "policy": {"installation": "INSTALLED_BY_DEFAULT", "authentication": "ON_INSTALL"},
            "category": "Productivity",
        }],
    }


def install_bundled(framework: Path, repo: Path, force: bool = False) -> list[str]:
    """The install set only (hooks, agents, settings, AGENTS.md), for a repository
    worked through wire-agent, which carries the plugin itself: no copy of the
    plugin and no repository marketplace. The hooks find the plugin from the
    marker, which names the unpacked framework on this machine (the marker is
    machine-specific either way)."""
    written: list[str] = []
    src_install = framework / "install"
    for rel in [r for r in INSTALL_FILES if r != ".agents/plugins/marketplace.json"] + sorted(
            str(p.relative_to(src_install)) for p in (src_install / ".codex/agents").glob("*.toml")):
        src = src_install / rel
        dst = repo / rel
        if dst.exists() and not filecmp.cmp(src, dst, shallow=False) and not force:
            raise FileExistsError(f"{rel} exists and differs; pass --force to replace it")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        written.append(rel)
    marker = repo / ".codex" / "hooks" / "wire_plugin_root.txt"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(str(framework.resolve()) + "\n", encoding="utf-8")
    written.append(str(marker.relative_to(repo)))
    left = [r for r in REPO_COPY if (repo / r).exists()]
    if left:
        written.append("NOTE: " + " and ".join(left) + " from an earlier install are still here; wire-agent does not need "
                       "them (it carries the framework), so they can be removed with git rm -r")
    return written


# ---------------------------------------------------------------- main

def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("agents")
    a.add_argument("--src", required=True, type=Path)
    a.add_argument("--out", required=True, type=Path)
    c = sub.add_parser("commands")
    c.add_argument("--out", required=True, type=Path)
    k = sub.add_parser("check")
    k.add_argument("plugin", type=Path)
    k.add_argument("--version")
    k.add_argument("--commands", type=int)
    k.add_argument("--agents-src", type=Path)
    bm = sub.add_parser("bundle-marketplace")
    bm.add_argument("--out", required=True, type=Path)
    i = sub.add_parser("install")
    i.add_argument("plugin", type=Path)
    i.add_argument("repo", type=Path)
    i.add_argument("--force", action="store_true")
    args = ap.parse_args(argv[1:])

    if args.cmd == "bundle-marketplace":
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(bundle_marketplace(), indent=2) + "\n", encoding="utf-8")
        return 0
    if args.cmd == "agents":
        names = build_agents(args.src, args.out)
        print(f"{len(names)} agents: {', '.join(names)}")
        return 0
    if args.cmd == "commands":
        entries = commands_catalogue(sys.stdin.read().split("\n"))
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(entries, indent=2) + "\n", encoding="utf-8")
        print(f"{len(entries)} commands")
        return 0
    if args.cmd == "check":
        problems = check_plugin(args.plugin, args.version, args.commands, args.agents_src)
        for p in problems:
            print(f"FAIL  {p}")
        print("codex plugin: OK" if not problems else f"codex plugin: {len(problems)} problem(s)")
        return 1 if problems else 0
    if args.cmd == "install":
        try:
            written = install(args.plugin, args.repo, args.force)
        except FileExistsError as exc:
            print(f"refused: {exc}")
            return 1
        for w in written:
            print(f"wrote {w}")
        print("Trust the hooks once in Codex with /hooks.")
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
