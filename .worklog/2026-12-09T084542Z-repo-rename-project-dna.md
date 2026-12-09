**Their words:**

[pasted: rename to ramamergim/project-dna: update the git remote, rename the marketplace to "projectdna" (install projectdna@projectdna), update README/demo/scripts, run ./check and the unit tests, commit and push normally, then verify an anonymous clone and a fresh `claude plugin install projectdna --marketplace ramamergim/project-dna --scope project` with the hooks firing, remove the test install, and put the working commands in the README; about 10 lines]

**What I did:**

- I set `origin` to https://github.com/ramamergim/project-dna.git and removed the extra `public` remote, which still pointed at the old name.
- In marketplace.json, I renamed the marketplace to `projectdna` and added a description, which fixed the validation warning. The plugin name stays `projectdna`.
- I updated the README install, uninstall and marketplace lines. demo/ and harness/run.py had no references to the old name. I left the old work-log entries and harness reports alone, since they're history.
- Plugin and marketplace validation pass, the unit tests pass (99) and `./check` has no FAIL. I committed and pushed normally.
- An anonymous clone (`GIT_TERMINAL_PROMPT=0`, no credential helper) worked.
- On a fresh project, `claude plugin install projectdna --marketplace ramamergim/project-dna --scope project` installed `projectdna@projectdna`. A session there learned the rule, reminded, escalated and blocked, and `/projectdna:health` showed it.
- I removed the test install and the marketplace entry, and recorded the verification in the README.

**Files changed:** .claude-plugin/marketplace.json, README.md

**Where it stands:** Done and pushed.
