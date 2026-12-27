# quill-gha

An AI pull request review as a reusable GitHub Actions workflow.
Claude Code reviews a pull request with the `agentdev:pr-review` skill of
[agent-devcontainer](https://github.com/plume-works/agent-devcontainer) and posts
the review as `plume-works-quill[bot]`.

Any repository with the Quill App (`plume-works-quill`) installed can call the
workflow, in any organization or personal account. A review needs the credentials
of that App; another App does not work. The App and the environment name are
hard-coded. An `ADR-NNNN` in a comment names a decision
record in
[agent-devcontainer](https://github.com/plume-works/agent-devcontainer/tree/main/docs/knowledge/data/adr).

## Call the workflow

1. Add `.github/workflows/ai-responder.yml`. The file name and the job name
   `review` are fixed: the `pr-request-ai-review` skill looks up the runs of
   `ai-responder.yml`, and the checks take the job's name as their prefix.

   ```yaml
   name: AI Responder

   on:
     pull_request_review:
       types: [submitted, dismissed, edited]
     pull_request:
       types: [opened, reopened, ready_for_review, synchronize, labeled, unlabeled]

   jobs:
     review:
       permissions:
         contents: read
         pull-requests: write
         issues: write
         actions: read
       uses: plume-works/quill-gha/.github/workflows/ai-review.yml@<commit> # main
       secrets:
         CLAUDE_CODE_OAUTH_TOKEN: ${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}
         QUILL_APP_CLIENT_ID: ${{ secrets.QUILL_APP_CLIENT_ID }}
         QUILL_APP_PRIVATE_KEY: ${{ secrets.QUILL_APP_PRIVATE_KEY }}
   ```

   Set no `concurrency` in this file: the called workflow has its own group.
   Pass the three secrets by name: a called job gets an empty environment secret
   when the caller does not pass it. Do not use `secrets: inherit`, which passes
   every secret of the repository.

2. Create the environment `plume-works-review` with three secrets:
   - `CLAUDE_CODE_OAUTH_TOKEN`: the Claude Code token that the review runs on
   - `QUILL_APP_CLIENT_ID`: the client ID of the Quill App
   - `QUILL_APP_PRIVATE_KEY`: the private key of the Quill App

3. Install the Quill App (`plume-works-quill`) on the repository.

4. Create the labels `request-ai-review` and `block-ai-reviews`.

5. Require the check `review / ai-review-present` in the ruleset of `main`.

## Labels

- `request-ai-review` requests a review of the current head. The review removes
  the label when it finishes.
- `block-ai-reviews` stops new reviews while it is on the pull request. It does
  not lift the required check.

## Pull requests by bots

A pull request by a bot gets no automatic review. The workflow approves a pull
request by a trusted bot (`TRUSTED_BOT_ACTORS`) while all its pushes and commits
are the bot's own and every commit has a verified signature. Otherwise it
withdraws that approval.

Add `request-ai-review` to get a normal review, for example after a person adds a
commit. A push by a bot neither starts nor cancels a review. The workflow never
approves over a requested or finished AI review. `ai-review-present` does not
require a review on a trusted bot's pull request, so only a required approval in
the ruleset holds the merge.

If you remove the label before a review ran, the trusted-bot approval comes with
the bot's next push, or when you re-run the job `Approve trusted-bot pull request`.

## Earlier reviews

When a review starts, it dismisses the earlier approvals of the Quill App on the
pull request, so a required approval waits for the new review. An earlier change
request stays. Where the ruleset requires an approval, it blocks the merge until
the App approves. An earlier change request or comment-only review still
satisfies the required check. Reviews by people stay as they are.

## Pins

The review runs in `ghcr.io/plume-works/core`, pinned by digest, with the
agent-devcontainer catalog at `AGENTDEV_COMMIT`. Renovate moves both pins and the
uv version. `tests/test_permission_probes.py` replays the commands that the review
may and may not run against the pinned image and catalog. To run it locally, set
`QUILL_PROBE_CATALOG` to a clone of agent-devcontainer at `AGENTDEV_COMMIT`:

```bash
bun test
QUILL_PROBE_CATALOG=<clone> uvx pytest tests
```
