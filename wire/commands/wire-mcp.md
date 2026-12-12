---
name: wire-mcp
description: "Wire: Wire-aware MCP server overview and pre-flight check — list servers with Wire purpose, view details, check release readiness"
---

Run the Wire command `mcp` with the `wire` skill, exactly as if the user
had typed `/wire mcp` followed by the text they gave after this command.

Text given after this command: $ARGUMENTS

If that line still shows the literal placeholder, use the text the user
typed after the command instead; it may be empty.

Arguments the command takes: `[list/view/check] [server-name or release-folder]`.

Follow the wire skill's steps: resolve the command in
`skills/wire/references/commands.json`, read its specification and run it.
