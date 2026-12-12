---
name: wire-upgrade
description: "Wire: Upgrade a release folder's status.md to the current plugin version schema — adds missing sections, surfaces new commands, never overwrites existing values"
---

Run the Wire command `upgrade` with the `wire` skill, exactly as if the user
had typed `/wire upgrade` followed by the text they gave after this command.

Text given after this command: $ARGUMENTS

If that line still shows the literal placeholder, use the text the user
typed after the command instead; it may be empty.

Arguments the command takes: `[release-folder] [--dry-run]`.

Follow the wire skill's steps: resolve the command in
`skills/wire/references/commands.json`, read its specification and run it.
