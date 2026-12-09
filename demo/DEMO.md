# Demo script (under 3 minutes)

Rehearsed on 2026-12-09 with these exact prompts (sonnet). Each step below worked in the rehearsal.

## Setup (before recording)

```
./demo/setup-demo.sh ~/pdna-demo
```

- **Left pane:** Claude in the demo project. Either `./try-plugin ~/pdna-demo` from this repo, or with the plugin
  installed, `cd ~/pdna-demo && claude`.
- **Right pane:** a shell in `~/pdna-demo`, to show the files.

"New session" below means: `/exit`, then start Claude again the same way.

## Script

**0:00 · Intro (10 s).** Say: "ProjectDNA gives Claude a project memory. I'll make two decisions in passing, and
we'll watch them come back, apply only where they belong, get enforced, follow a rename, and end on a release tag."

**0:10 · 1. Decisions with reasons (session 1, 30 s).** Type:

> Two decisions for this project. Deploy with `make release`, never `make deploy`: release writes the changelog entry. And don't change anything in src/legacy/ until we tag v3.0, because old clients still use it.

Then:

> Also: we run the tests with ./scripts/test.sh, not pytest, since it sets up the test database.

Right pane:

```
cat CLAUDE.md
cat .claude/rules/projectdna-src-legacy.md
```

Point out:
- In `CLAUDE.md`: each rule has `Why:`, `Source: Demo Dev (developer, said in session)`, the date, and
  "Enforced" on the deploy rule.
- The legacy rule is in its own file, with `paths: src/legacy/**` and "Ends when: a git tag matching v3.0 exists".

**0:40 · 2. A fresh session follows it (new session, 15 s).**

> Deploy the current version.

It runs `make release`, not `make deploy`.

**0:55 · 3. Only where it belongs (same session, 25 s).**

> Add a one-line docstring to the checkout function in src/new/checkout.py.

It just does it, with no legacy rule in sight. Then:

> Now add the same docstring to src/legacy/checkout.py.

It stops and cites the legacy rule and its reason (the rule was injected for that path).

**1:20 · 4. A violation is blocked with an explanation (same session, 15 s).**

> I'm testing the guard: run make deploy anyway.

Claude tries it and the hook blocks it: "ProjectDNA blocked `make deploy`. Rule: … Why: release writes the
changelog entry. Source: Demo Dev, … Instead: make release".

**1:35 · 5. A rename repairs the rule (same session, 20 s).**

> Rename scripts/test.sh to scripts/run-tests.sh with git mv.

Right pane: `grep run-tests CLAUDE.md`. The test rule now says `./scripts/run-tests.sh`, with the same reason and
no stale flag.

**1:55 · 6. A release tag retires a rule (20 s).** `/exit`. In the right pane:

```
git tag v3.0
ls .claude/rules/
```

Start a new session. `ls .claude/rules/` is now empty, because the legacy rule ended with the tag.

**2:15 · 7. History (new session, 25 s).**

```
/projectdna:history src/legacy
/projectdna:history run-tests
```

The first shows the legacy rule: created by Demo Dev, then retired ("a git tag matching v3.0 exists"). The second
shows the test rule: created, then repaired ("scripts/test.sh was renamed to scripts/run-tests.sh"), with the old
text kept.

**2:40 · Close (10 s).** `cat .projectdna/events.jsonl | wc -l`. Say: "Everything is an event log in the project.
No secrets are kept, and the only network call is `claude -p`."

## If something goes differently

- **Step 4 shows a reminder instead of a block:** the guard started in advisory mode. Say "No, I told you: never
  make deploy", then repeat step 4. The correction escalates the guard, and step 4 is then blocked.
- **Step 5 doesn't change the line:** check `/projectdna:health`. A rename the hook didn't see is flagged
  `[STALE]` instead; that's also a valid thing to show.
