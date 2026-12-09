---
description: Where a ProjectDNA rule came from and everything that happened to it (read-only)
argument-hint: <rule id, or words from the rule>
allowed-tools: Bash(python3:*)
---
!`python3 "${CLAUDE_PLUGIN_ROOT}/hooks/cli.py" history $ARGUMENTS`

Show the ProjectDNA output above to the user exactly as it is, in a code block. Don't run or change anything else.
