**Their words:**

delete the backup ref

**What I did:** I deleted filter-branch's backup ref `refs/original/refs/heads/main` with `git update-ref -d` and checked that no refs/original refs remain. I committed this entry locally and did not push it.

**Files changed:** none (git ref removed)

**Where it stands:** Done. Two work-log commits are local and not pushed.
