# Refine the build brief

**Their words:**

we were in a previous session and it said: 

 "Build the plugin described in BRIEF.md, in solution/, following the time plan." Delete BRIEF.md before you submit, or leave it in as a design note.

Two smaller things:
- Also set your name as owner in .claude-plugin/marketplace.json.
- Their ./check warns about personal paths in the work log, so tell the new session to write [removed] instead of /Users/....

 but before that, let's refine it better here

**What I did:**
- I rewrote BRIEF.md: one-line JSON metadata under `nsit:` (no YAML parser needed), a `trigger` field for "moment" scoping, an explicit guard escalation (`violate` -> `guard: true` -> deny), a Step 0 to verify hook fields against the docs, a hook test harness, a job-to-mechanism/demo table, a timed plan with a cut list, and the two housekeeping items (marketplace owner, `[removed]` in the work log).
- No plugin code written yet.

**Files changed:** BRIEF.md

**Where it stands:** waiting for them: they review the refined brief, then start the build session.
