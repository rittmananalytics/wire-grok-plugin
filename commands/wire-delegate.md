---
name: wire-delegate
description: "Wire: Decompose a release's pending work into typed tasks and dispatch to specialist local subagents"
---

Run the Wire command `delegate` with the `wire` skill, exactly as if the user
had typed `/wire delegate` followed by the text they gave after this command.

Text given after this command: $ARGUMENTS

If that line still shows the literal placeholder, use the text the user
typed after the command instead; it may be empty.

Arguments the command takes: `<release-folder>`.

Follow the wire skill's steps: resolve the command in
`skills/wire/references/commands.json`, read its specification and run it.
