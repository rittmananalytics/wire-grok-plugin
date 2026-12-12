---
name: wire-help
description: "Wire: Show help for Wire Framework commands"
---

Run the Wire command `help` with the `wire` skill, exactly as if the user
had typed `/wire help` followed by the text they gave after this command.

Text given after this command: $ARGUMENTS

If that line still shows the literal placeholder, use the text the user
typed after the command instead; it may be empty.

Arguments the command takes: `[<command>]`.

Follow the wire skill's steps: resolve the command in
`skills/wire/references/commands.json`, read its specification and run it.
