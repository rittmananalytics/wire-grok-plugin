---
name: wire-archive
description: "Wire: Archive a completed project"
---

Run the Wire command `archive` with the `wire` skill, exactly as if the user
had typed `/wire archive` followed by the text they gave after this command.

Text given after this command: $ARGUMENTS

If that line still shows the literal placeholder, use the text the user
typed after the command instead; it may be empty.

Arguments the command takes: `<project-folder>`.

Follow the wire skill's steps: resolve the command in
`skills/wire/references/commands.json`, read its specification and run it.
