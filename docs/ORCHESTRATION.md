# Orchestration state (parallel agent run)

Run the PLAN.md tasks with background agents, at most **3 at a time**, each in its own git worktree.
Each agent implements one task, opens a PR, rebases on `origin/main` and squash-merges it itself.
The orchestrator (main session) only schedules, records state here, and cleans up.

**Source of truth for "done":** the status column in `docs/PLAN.md` on `origin/main`.
This file records what is in flight, PR numbers, and the procedure.

## Resume after a context/token reset

1. `git switch main && git pull --ff-only`.
2. Read this file (only this file + PLAN.md's task table; no need to re-read briefs).
3. For each row in "Runs" with state `RUNNING`: check `gh pr list --state all --head <branch>`.
   - PR merged → mark `MERGED`, clean up its worktree (see Cleanup).
   - PR open / no PR → the agent died: inspect the worktree (`git worktree list`), either finish it
     in place or delete the worktree + branch and re-spawn the task.
   - Agent stopped by a usage/rate limit: its uncommitted work stays in its worktree. Same session →
     SendMessage the agent to resume. New session (old agents unreachable) → spawn a fresh agent WITHOUT
     `isolation`, told to `cd` into that existing worktree, inspect `git status`/`git log`, and finish the
     task from the template's step 3 onward.
4. Pick the next wave from "Waves", filtered by PLAN.md dependencies all `DONE`. Spawn ≤ 3 agents with
   the prompt template below, add rows to "Runs", commit + push this file to `main`.

## Waves (dependency order)

| Wave | Tasks | Notes |
|---|---|---|
| 1 | P0-2 | Foundation, alone. Creates shared venv. |
| 2 | P0-3, P0-6, P4-1 | All need only P0-2. |
| 3 | P0-4, P1-1, P1-3 | P4-2 also unblocked (needs P0-6) → fill next free slot. Perf agents do A/B back-to-back vs origin/main (CPU shared). |
| 4 | P0-5, P1-2, P1-4, P4-2 | |
| 5 | P1-5, P1-6, P1-7, P3-2 | P3-2 waits for a free slot. |
| 6 | P2-1, P3-1 | |
| 7 | P2-2, P2-5 | |
| 8 | P2-3, P2-4 | P2-3 waits for a free slot. |
| 9 | P4-3, P5-1 | |
| 10 | P4-4 | |

Slots are filled greedily: whenever an agent finishes, start the next unblocked task.

## Model / effort per task

opus = architecture, security, concurrency, AI pipeline. sonnet = infra, tooling, docs.

| Task | Model | Effort | | Task | Model | Effort |
|---|---|---|---|---|---|---|
| P0-2 | opus | high | | P1-7 | opus | high |
| P0-3 | opus | medium | | P2-1 | opus | high |
| P0-4 | opus | high | | P2-2 | opus | high |
| P0-5 | sonnet | high | | P2-3 | opus | high |
| P0-6 | sonnet | high | | P2-4 | opus | high |
| P1-1 | opus | high | | P2-5 | sonnet | high |
| P1-2 | opus | high | | P3-1 | sonnet | high |
| P1-3 | opus | medium | | P3-2 | sonnet | high |
| P1-4 | opus | high | | P4-1 | sonnet | medium |
| P1-5 | opus | high | | P4-2 | sonnet | medium |
| P1-6 | opus | high | | P4-3 | sonnet | high |
| | | | | P4-4 | sonnet | high |
| | | | | P5-1 | sonnet | high |

## Environment facts (shared by all agents)

- Windows 10, Git Bash + PowerShell. `gh` logged in as repo owner; `main` is not protected.
- No system Python 3.11: shared venv at `C:/Users/n21dc/.venvs/camera-ai` (created by P0-2 with
  `uv venv --python 3.11`). Activate: `source /c/Users/n21dc/.venvs/camera-ai/Scripts/activate`.
- Docker 29 and Node 22 are installed.
- ADR numbers: before creating docs/adr/NNNN-*.md, check origin/main for the next free number (two
  parallel tasks both took 0002 once).
- The GitHub repo is PUBLIC: never put secrets, security findings about live credentials, real hostnames
  or personal data into commits, PR text or this file. Report such findings only in the agent's final reply.
- Worktrees have no `CameraServer/.env` and no `storage/` data (both git-ignored). Never copy or print
  `.env` values; run with env vars / `.env.example` dummies. Model weights are tracked, so they exist.

## Runs

| Task | Model/effort | Branch | PR | State | Notes |
|---|---|---|---|---|---|
| P0-2 | opus/high | task/P0-2 | #2 | MERGED | wave 1. New OPS-6 (no H.264 in Linux OpenCV) |
| P0-3 | opus/medium | task/P0-3 | #4 | MERGED | wave 2. New BUG-13, BUG-14 |
| P0-4 | opus/high | task/P0-4 | #6 | MERGED | wave 3. USER STEPS: apply 2 migrations, new .env keys (see PR #6). New SEC-9, BUG-15, OPS-8 |
| P0-5 | sonnet/high | task/P0-5 | #8 | MERGED | wave 4. USER STEPS: deploy admin-users function (see PR #8) |
| P0-6 | sonnet/high | task/P0-6 | #5 | MERGED | wave 2. Baseline in BENCHMARKS.md. New PERF-8, OPS-7 |
| P1-1 | opus/high | task/P1-1 | #9 | MERGED | wave 3. S2 CPU 102%→6% |
| P1-2 | opus/high | task/P1-2 | #11 | MERGED | wave 4. BUG-15 fixed too. New BUG-17 |
| P1-3 | opus/medium | task/P1-3 | #7 | MERGED | wave 3. S3 11.4→14.2 fps. New BUG-16 |
| P1-4 | opus/high | task/P1-4 | #12 | MERGED | wave 4. Gallery-swap stall 700→~200 ms. New OPS-9 (set PYTHONUTF8=1) |
| P1-5 | opus/high | task/P1-5 | #14 | MERGED | wave 5. S4 RAM 734→491 MB, 4→1 YOLO loads. best.onnx fixed batch=1 → new PERF-10 |
| P1-6 | opus/high | task/P1-6 | #15 | MERGED | wave 5. USER STEP: apply recordings migration. OPS-6 fixed too. New BUG-19 |
| P1-7 | opus/high | task/P1-7 | #13 | MERGED | wave 5. USER STEP: apply events migration. OPS-7, BUG-16 fixed. New SEC-10, BUG-18 |
| P2-1 | opus/high | task/P2-1 | #16 | MERGED | wave 6. MediaMTX 1.23.0; ingest 3.23→0.70 Mbit/s. USER STEPS: MEDIAMTX_HOOK_SECRET, MEDIAMTX_INTERNAL_PASSWORD (PR #16) |
| P2-2 | opus/high | task/P2-2 | #18 | MERGED | wave 7. Worker + Redis 8.10.2; zone update <230 ms. TEMP dual event path (WORKER_LOCAL_EVENT_DELIVERY) → P2-3 removes. New BUG-22, BUG-23 |
| P2-3 | opus/high | task/P2-3 | #21 | MERGED | wave 8. Consumer group + DLQ, 0 lost/0 dup over kills (ADR 0005). USER STEPS: notification_log migration, run event-consumer, drop WORKER_LOCAL_EVENT_DELIVERY. New BUG-26, OPS-11 |
| P5-1 | sonnet/high | task/P5-1 | #23 | MERGED | wave 9. Mocked Claude only (no key, no cost); ADR 0006. USER STEPS: migration, ANTHROPIC_API_KEY, AI_DESCRIBE_ENABLED, per-camera opt-in. New SEC-11, BUG-27 |
| P2-4 | opus/high | task/P2-4 | #22 | MERGED | wave 8. Glass-to-glass MJPEG 100→WebRTC 52 ms p50; BUG-22 fixed. USER STEPS: MEDIAMTX_WEBRTC_ADDITIONAL_HOSTS, ports 8189/8889/8888. New PERF-11, OPS-12 |
| P4-3 | sonnet/high | task/P4-3 | #24 | MERGED | wave 9. S3 842→118% CPU (legacy), S4 3.4→13.4 fps; bottleneck = one OpenVINO detector ~21 det/s. New PERF-12, PERF-13, OPS-13 |
| P4-4 | sonnet/high | task/P4-4 | #25 | MERGED | wave 10 (last task). README, ARCHITECTURE, ADR 0007–0012, INTERVIEW. New OPS-14, OPS-15, OPS-16 |
| P2-5 | sonnet/high | task/P2-5 | #20 | MERGED | wave 7. VITE_API_BASE_URL (ADR 0004). USER STEPS: camera_columns migration, VITE_API_BASE_URL. New BUG-24, BUG-25 |
| P3-1 | sonnet/high | task/P3-1 | #19 | MERGED | wave 6. Default OpenVINO FP32 + best_dynamic.onnx (43 vs 72 ms/frame); PERF-10 fixed; ADR renumbered 0003 by orchestrator. New OPS-10 |
| P3-2 | sonnet/high | task/P3-2 | #17 | MERGED | wave 5. FACE_THRESHOLD 0.5→0.37, strategy mean, min face 32px. New BUG-20, BUG-21 |
| P4-1 | sonnet/medium | task/P4-1 | #3 | MERGED | wave 2. CI live: later PRs must wait for checks |
| P4-2 | sonnet/medium | task/P4-2 | #10 | MERGED | wave 4. Merged before PR CI finished; main CI verified green afterwards |

All MERGED rows: worktree + branches already cleaned up.

## Cleanup (after each merge, and at the very end)

ALL TASKS MERGED (2026-12-23). No worktrees or task/* branches remain. Two empty folders
(`.claude/worktrees/agent-aa41790cedd36feff`, `agent-a57b86713b244fac6`) are held open by a running
process (git-ignored, harmless); delete them after restarting VS Code.
P4-4 note: ADRs 0001–0006 already exist with different topics than the P4-4 brief lists; keep them and add
only the missing topics with the next numbers.


```bash
git switch main && git pull --ff-only
git worktree list                       # find the agent's worktree
git worktree remove --force <path>      # only after its PR is merged
git branch -D <branch> 2>/dev/null; git push origin --delete <branch> 2>/dev/null
git worktree prune && git fetch --prune
```

## Agent prompt template

Fill `<ID>`, `<PARALLEL>` (other tasks running at the same time and the areas they touch).

```text
You are implementing task <ID> of the Camera-AI refactor plan, alone, in an isolated git worktree
(your current directory). Nobody will answer questions: the repo owner has granted full authority to
decide, commit, push, open a PR and merge it. Work autonomously to completion.

1. Read CLAUDE.md, docs/prompts/README.md, docs/prompts/<ID>.md, the <ID> row in docs/PLAN.md and the
   REVIEW IDs it closes in docs/REVIEW.md. Read the real code before changing it (briefs predate it).
2. Start a branch: git fetch origin && git switch -c task/<ID> origin/main
3. Commit and push work-in-progress to your branch at milestones (survives interruptions).
   Implement exactly the brief's scope ("Ngoài phạm vi" is the boundary). New problems found → add to
   docs/REVIEW.md with a new ID, don't fix them.
   Running in parallel with you: <PARALLEL>. Avoid unrelated edits to their areas to limit conflicts.
4. Environment: see "Environment facts" in docs/ORCHESTRATION.md (shared venv path, no .env in the
   worktree; never print or copy CameraServer/.env values). Install new deps into the shared venv and
   pin them in CameraServer/requirements*.txt.
5. Still forbidden even with full authority: rewriting history of main, force-pushing main, running
   migrations against the real Supabase project, rotating secrets, deleting user data. Write the
   steps for the user in the PR body and in the task's Changelog line instead.
6. Verify per the brief's "Kiểm chứng". If a step cannot run (no camera, no Supabase, no GPU), say so.
   If tests/lint exist (after P4-1): pytest and npm run lint must pass, and before merging wait for
   CI with `gh pr checks <n> --watch` until every check has COMPLETED and passed (re-run the command if
   it returns while checks are pending or none are listed yet); fix failures before merging.
7. Bookkeeping in the same branch: PLAN.md row → DONE, add one Changelog line at the END of the list
   (`2026-MM-DD · <ID> · what changed · measured numbers`), REVIEW IDs → `FIXED (<ID>)`, update
   CLAUDE.md if commands/architecture/API changed. Do NOT edit docs/ORCHESTRATION.md; if it conflicts
   during a rebase, take origin/main's version of that file unchanged.
8. Self-review `git diff origin/main...HEAD` for bugs and leftovers. Commit (message starts with
   "<ID>: ", ends with the line `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`), push,
   then `gh pr create --base main` (title "<ID>: ...", body: summary, verification done/skipped, user
   follow-ups; end the body with `🤖 Generated with [Claude Code](https://claude.com/claude-code)`).
9. Merge loop: git fetch origin && git rebase origin/main (resolve conflicts; in PLAN.md/REVIEW.md
   keep both sides, Changelog lines in date order), re-run quick checks, git push --force-with-lease,
   then `gh pr merge <n> --squash` (no --delete-branch: main is checked out in another worktree).
   If GitHub says not mergeable, repeat the loop. Confirm with `gh pr view <n> --json state`.
10. Final reply (≤ 250 words): PR URL + merged state, what changed, what was verified/skipped,
    new REVIEW IDs, follow-ups for the user.
```
