---
name: sync-docs
description: Compare the docs with what changed in each module since the last sync, using one parallel agent per module, then plan the updates.
argument-hint: "[module ...]"
disable-model-invocation: true
---

# Sync docs

Modules to sync: $ARGUMENTS (none given means all).

[modules.json](modules.json) lists each module's `paths`, its `docs`, and `synced`: the commit its docs were last checked against.

## 1. Find what changed

For each module, run both from the repository root:

```bash
git diff --stat <synced> -- <paths>
git status --short -- <paths>
```

The first covers commits and uncommitted edits, the second shows new files. Skip modules where both are empty. If a `synced` commit no longer exists, ask the user which commit to use.

If nothing changed, say so and stop.

## 2. Start one agent per changed module, in parallel

Start them all in a single message with `subagent_type: "Explore"`. Fill in this prompt for each:

> You are checking the docs of the `<module>` module. Read only: do not edit files or change any system.
>
> 1. Run `git diff <synced> -- <paths>` and read any new files: `<new files>`. Leave out lock files and `*.enc.yaml`. Ignore changes that only touch comments or formatting.
> 2. For each real change, find every statement it affects in `<docs>` and in the parts of the root `README.md` about this module.
> 3. Check each statement against the current files, not only the diff. The files are the truth, the docs are what may be wrong.
> 4. Look for facts a reader needs that no doc mentions, such as a new app, host, public endpoint or manual step. Do not suggest documenting details that are clear from the code.
>
> Return one entry per problem: doc `file:line`, the current text, the evidence as `file:line`, and the proposed text. If the docs are correct, return "No drift". List anything you could not verify separately. Never include secret values.

## 3. Plan

Agents do not see each other's results, so before planning:

- Open the evidence for each entry and drop any that does not hold.
- Merge entries for the same line; several modules share the root `README.md`.

If no entry is left, go to step 5. Otherwise call EnterPlanMode and write the plan: one table per doc with the line, the current text, the new text and the evidence, then the unverified items. Wait for approval.

## 4. Apply

Make only the approved edits, and keep each doc's tone and structure. Do not touch history: `INCIDENT-*.md`, `findings/`, `TROUBLESHOOTING.md`, `backlog/`, `proposed-automation/`, or published changelog entries.

## 5. Record

Set `synced` to the output of `git rev-parse HEAD` for each module that was checked, including those with no drift. Leave it unchanged for a module whose agent failed, whose edits were rejected, or that has uncommitted changes, so the next run checks it again.

Finish with the docs that changed and the modules that were skipped. Do not commit.
