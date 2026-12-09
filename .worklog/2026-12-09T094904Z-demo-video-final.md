**Their words:**

yes, generate the audio with Samantha

**What I did:**

- I generated the 10 narration clips with `say -v Samantha -r 175`, from the script the user approved.
- I checked the full take, recorded from real interactive Claude Code sessions in a fresh demo project. Every step behaved as in the dry run, with no permission prompts and no personal strings in the recording. The event log had 7 events, as the outro says.
- I rendered it with agg and ffmpeg: a title card before each step, waiting and thinking sped up and long pauses capped. Terminal output was not edited.
- Each step's narration starts after its card, and each segment lasts longer than its narration.
- First render problems I fixed: the narration overlapped the cards and the screens went by too fast. I also hid the cursor on the cards.
- The result is a 2:18 MP4 on the Desktop: H.264 1596x1200 with AAC audio. The video and audio streams have the same length in every part.
- I checked frames against the narration.
- I uninstalled the plugin from both demo projects, removed the projectdna marketplace, deleted the demo folders and stopped tmux.
- Nothing committed or pushed; the video and audio are not in the repo.

**Files changed:** none in the repo (video at ~/Desktop/projectdna-demo.mp4)

**Where it stands:** Done; waiting for the user to watch the video.
