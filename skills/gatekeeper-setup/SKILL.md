---
name: gatekeeper-setup
description: Set up gatekeeper for a workspace. Scans each repo, shows the person what it found with evidence, asks only what the repo cannot answer, and writes a profile that loads. Use for /gatekeeper-setup, or when a gatekeeper tool says a repo is not configured.
argument-hint: "[--check | --update]"
---

# Gatekeeper setup

Setup turns each repo into a profile the person confirms: `config.yml`, `setup.lock.json` and `profile/` under the repo's `.gatekeeper/` folder (or under the person's gatekeeper config folder, when the workspace keeps profiles outside its repos), plus the machine file that maps the repo to its clone. Every value comes from a scan with evidence or from the person's own answer. The `gatekeeper-tools` server holds the interview, so a stopped setup resumes where it stopped.

## Rules

- Never invent a value, and never answer a question for the person. Values come from tool results or from what the person says.
- Never ask for a secret. Ask for the path to the file that holds it.
- Never edit `config.yml`, `setup.lock.json`, `learned/` or the machine file by hand. Only `setup_propose` and `setup_learn` write them.
- Never commit. Setup leaves untracked files and returns the `git add` command for the person.

## 1. Name the workspace and the repos

Ask the person for a workspace name (lowercase letters, digits, `-` or `_`) and, for each repo, its `owner/name` slug and local clone path. If they have done this before, the same names resume their setup.

## 2. Run the interview, one repo at a time

For each repo, call `setup_propose` with `repo_path`, `slug` and `workspace`. Call it again after each result until `data.next` is `done`. Each call asks the person one step, in the app:

1. The confirm screen: every value found or inferred, with the file and line or the API call it came from. The person approves all of it at once, and names any field they want to be asked about instead.
2. Batches of up to 5 questions, each with a default. Skipping a question leaves a named gap. A required field is asked again until it is answered.
3. The write. The server checks the profile with the same loader a review uses. If the loader rejects a field, it becomes a question again, and `data.reopened` names it. If a profile is already there, the person must agree in the app to replace it.

Before each call, tell the person in one line what comes next, from `data.next` and `data.batch`.

### When the app cannot show the server's form

The result then carries the step for you to relay. Show it, wait for the person's reply, and pass the reply on unchanged:

- `data.screen`: show it as it is. When the person approves, call again with `approve_screen: true`, and with `change` set to the fields they want asked instead.
- `data.questions`: show each `question` with its `default`, `note` and `seen` evidence, numbered. Call again with `answers`, a map from each `field` to the person's reply. Pass `skip` for a skipped question and the default when they accept it. Lists and mappings take YAML, such as `[a, b]` or `{method: GET, path: /x}`.

Without the app's form, an existing profile is never replaced. Tell the person to move it aside, then call again.

## 3. Report

When a repo is `done`, tell the person:

- the files in `data.written`, and the `data.git_add` command if there is one
- each gap in `data.gaps`, and that checks which need it will not run until it is filled
- each derived value in `data.derived`, such as actor logins. The seed must create those actors.

Then smoke the profile. Tell the person it runs the repo's own install, build, migrate and seed commands, and call `setup_validate` with `workspace` and `repo` once they agree. Report each step's status from the result. On the first FAIL, show its fix-it, which names the profile field to change, and offer `/gatekeeper-setup --update` or a restart for that field. A WARN on the seed means a lower seed rung worked: say which, and that the configured seed needs fixing before reviews can use it.

For a person who wants to start a repo over, call `setup_propose` with `restart: true`. That throws the interview away and scans again. It never deletes a written profile.

## 4. Keep the profile current

A repo changes after setup. Three modes keep its profile true:

- `/gatekeeper-setup --check`: call `setup_drift` with `workspace` and `repo`. It scans again and writes nothing. Show each entry of `data.changes`: the field, `was` and `now`, the `evidence`, and its `level`. A `block` means reviews of this repo may be wrong until it is updated. Fields of a scanner in `data.unjudged` failed this time and were not compared.
- `/gatekeeper-setup --update`: call `setup_propose` as in step 2, with `update: true` on every call. The screen shows only what drifted, each with what it was, and questions cover only fields the scan can no longer answer. Skipping one keeps the profile's value. The profile is patched, not replaced, and `data.updated` names what changed. With no drift it writes nothing.
- `/gatekeeper-setup --learn`: call `setup_learn` with `workspace` and `repo` until `data.pending` is 0. Each call offers one thing past reviews taught, with its evidence: a check the person dropped as noise in two or more PRs (a suppression that expires after 90 days), or a gate class no route carried. The person approves, rejects, or leaves it for later. Nothing is saved without their approval. When the app cannot show the form, show `data.proposal.text` and its `evidence`, then pass the person's reply as `proposal` (its `id`) and `decision`. Approved items are untracked changes under `.gatekeeper/`, committed through the team's normal PR flow.

## Refusals

| Code | What to do |
|---|---|
| `cancelled`, `declined` | The person stepped away. Nothing was lost. Offer to resume. |
| `not_confirmed` | Nothing was saved. Ask what they want to change, then call again. |
| `approval_mismatch` | The interview moved on since that form was shown. Call again. |
| `no_elicitation` | Only the person can replace an existing profile, in an app that can ask. |
| `bad_input` | Show the reason. Fix the path, slug, workspace or field name it names. |
| `bad_config` | The draft does not load and no question covers it. Show the reason, then offer `restart`. |
| `bad_state` | A first setup of this repo is unfinished. Finish it before `--update`, or pass `restart`. |
| `not_configured` | The repo has no profile or lock yet. Run the full setup first. |
