---
name: wire-persona
description: "Wire: Show or set your role (persona) on this engagement, so commands with a persona variant focus on it"
---

Run the Wire command `persona` with the `wire` skill, exactly as if the user
had typed `/wire persona` followed by the text they gave after this command.

Text given after this command: $ARGUMENTS

If that line still shows the literal placeholder, use the text the user
typed after the command instead; it may be empty.

Arguments the command takes: `[set <persona>`.

Follow the wire skill's steps: resolve the command in
`skills/wire/references/commands.json`, read its specification and run it.
