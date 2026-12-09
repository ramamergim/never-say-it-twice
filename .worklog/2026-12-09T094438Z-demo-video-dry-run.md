**Their words:**

[pasted: instructions to record the demo video from real Claude Code sessions (tmux + asciinema/agg/ffmpeg, captions, under 3:00, no personal data, save to the Desktop, nothing committed or pushed) and add spoken narration with macOS `say`, with a dry run, sanity frames and narration review first; about 40 lines]

**What I did:**

- I installed tmux, asciinema, agg and ffmpeg with Homebrew. Homebrew's ffmpeg has no drawtext, so captions will be title cards rendered by agg.
- I wrote a driver that runs real interactive `claude` sessions in tmux, a clean `demo $` shell and a recorder that polls the tmux pane into an asciicast. The scripts are in the session scratchpad, not the repo.
- I did a dry run on a separate demo project, with the plugin installed at project scope and an allow-list for the demo commands. Every step worked. The hook blocked `make deploy` even though the settings allow it, so the deny-vs-allow check passed. No permission prompts came up.
- I rendered 4 frames and checked them: readable, no personal data.
- I drafted the narration (300 words), removing one line the screen doesn't show, and started the full take in the background.
- No audio generated yet; waiting for the user's OK on the script. Nothing committed or pushed.

**Files changed:** none in the repo

**Where it stands:** Waiting for the user to approve the narration script.
