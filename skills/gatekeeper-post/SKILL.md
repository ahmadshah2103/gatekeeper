---
name: gatekeeper-post
description: Post the drafted reviews of one finished gatekeeper run to GitHub, each only after the person approves its exact text in the app. Use for /gatekeeper-post <run>, or when the person asks to post a gatekeeper run's review.
argument-hint: "<run | ci-artifact-folder>"
---

# Gatekeeper post

The argument is one run ID. With none, call `run_status` on the run the person names, or ask which run.

When the argument is a folder, it is a CI run's artifact (downloaded with `gh run download`). Call `ci_import` with `path` set to it, and use the `data.run` it returns as the run below. Importing the same folder again returns the same run.

1. `run_status` on the run. Posting needs it `graded`, `drafted` or `approved`. In any other state, say which state it is in and stop: an earlier state means the review is not finished, and `posted` means every PR already has its review.
2. Load the `gatekeeper` skill and follow its step 11, "Draft, hold, post", for this run, from checkpoint 4 to teardown. Its rules on posted text and on asking the person hold here too.
3. Post only with `post_review`. It shows the person the PR, head, event and payload hash, and posts from their own login on their yes. Never post, comment or approve with `gh`, `curl` or another server's tools; the gatekeeper hooks refuse those during a run.
