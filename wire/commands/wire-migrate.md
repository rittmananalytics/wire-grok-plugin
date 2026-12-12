---
name: wire-migrate
description: "Wire: Migrate pre-v3.4.0 flat .wire/ layout to two-tier engagement/releases structure"
---

Run the Wire command `migrate` with the `wire` skill, exactly as if the user
had typed `/wire migrate` followed by the text they gave after this command.

Text given after this command: $ARGUMENTS

If that line still shows the literal placeholder, use the text the user
typed after the command instead; it may be empty.

Arguments the command takes: `(no arguments — auto-detects the .wire/ layout)`.

Follow the wire skill's steps: resolve the command in
`skills/wire/references/commands.json`, read its specification and run it.
