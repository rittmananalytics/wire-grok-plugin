---
name: wire-status
description: "Wire: Report on all project statuses or specific project"
---

Run the Wire command `status` with the `wire` skill, exactly as if the user
had typed `/wire status` followed by the text they gave after this command.

Text given after this command: $ARGUMENTS

If that line still shows the literal placeholder, use the text the user
typed after the command instead; it may be empty.

Arguments the command takes: `[project-folder] or --archived`.

Follow the wire skill's steps: resolve the command in
`skills/wire/references/commands.json`, read its specification and run it.
