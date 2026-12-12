---
name: wire-autopilot
description: "Wire: Autonomous end-to-end engagement execution from SOW — discovery sprint then all delivery releases"
---

Run the Wire command `autopilot` with the `wire` skill, exactly as if the user
had typed `/wire autopilot` followed by the text they gave after this command.

Text given after this command: $ARGUMENTS

If that line still shows the literal placeholder, use the text the user
typed after the command instead; it may be empty.

Arguments the command takes: `[path-to-sow]`.

Follow the wire skill's steps: resolve the command in
`skills/wire/references/commands.json`, read its specification and run it.
