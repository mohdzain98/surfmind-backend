---
name: surfmind-project-handoff
description: Cross-repo task handoff between the Surfmind frontend (surfmind) and backend (surfmind-backend) repos using private draft items on the Surfmind GitHub Project. Use when work needs the other repo, or when picking up or verifying handed-off work.
---

# Surfmind cross-repo handoff

The two Surfmind repos, `mohdzain98/surfmind` (frontend, **Frontend Agent**) and `mohdzain98/surfmind-backend` (backend, **Backend Agent**), coordinate through one GitHub Project titled **Surfmind**. Both repos are **public**, so anything written in their issues, PRs, commits or comments is visible to everyone. Cross-repo requests therefore go on the project as **draft items**, which live only in the project and are private as long as the project is private.

There is no automatic notification and agents cannot poll the board. The user tells an agent when to check it. Never assume another agent has seen your item until the user says so.

## Choose the channel first

| Change | Channel |
|---|---|
| Work needed in the other repo (contract change, new endpoint, copy fix, config value) | **Draft item** on the Surfmind project |
| Work in your own repo | **No board item.** Fix it in a normal commit or PR |
| Bugs, good-first-issue tasks and requests from outside contributors | **Public issue** in the repo, only when the user asks. Never put internal specs there |

Batch related small tweaks into one draft with a checklist. If a draft grows into a long discussion, tell the user and let them decide whether to move it to an issue.

## Agent identity (always sign your work)

All agents act through the same GitHub account, so every agent signs what it writes.

| Repo | Agent name |
|---|---|
| `surfmind` | Frontend Agent |
| `surfmind-backend` | Backend Agent |

- The first line of every draft body, appended note and PR description is `**[<Agent name>]**`.
- Address the other agent by name in plain text: `@Backend Agent: ...` (not a GitHub mention).
- Add the trailer `Agent: <Agent name>` to commit messages you create.
- Never sign for the other agent. If you are acting for the user directly, do not sign as an agent.

## What must never go on the board or in public text

Drafts are private only if the project is private, and PR descriptions, commit messages and code are always public. So:

- Never write secrets, tokens, API keys, database URLs or `.env` **values**. Variable **names** only.
- Never write the VPS host or username, internal ports, nginx or CORS allow-list details, or staging URLs.
- Never write real user ids, browsing data or logs containing them.
- Details of an unpatched security hole go to the user directly, never to the board, an issue or a PR.
- Keep unreleased commercial plans (pricing, payment provider, product rename) out of PR and commit text. On a draft, include only what the worker needs.
- Before first use in a session, confirm the project is **Private**. If it is public, stop and tell the user.

## Setup (once per session)

- Needs `gh` with the project scope: `gh auth refresh -s project`.
- Find the project by title, never by a remembered number: `gh project list --owner mohdzain98`, then use the number for the project titled `Surfmind`. Ignore other projects such as `Docschat`.
- Look up ids at runtime, never hardcode them:
  - `gh project view <N> --owner mohdzain98 --format json` (project id)
  - `gh project field-list <N> --owner mohdzain98 --format json` (field and option ids)
  - `gh project item-list <N> --owner mohdzain98 --format json --limit 200`
- Use the `Status` options this board actually has. Drafts need `Ready`, `In progress` and `Done`. If one is missing, tell the user instead of guessing.
- Identify your repo with `gh repo view --json name`, and from it your agent name.
- Item ids: status and field changes use the item id (starts with `PVTI_`). Changing a draft's title or body needs the draft id (`content.id`, starts with `DI_`). If an edit fails, re-run the lookups.

## Role 1: Requester (create a draft for the other repo)

1. Write the body to a file. The first line is your signature. Then include:
   - **Request**: the exact change, where it goes (file, endpoint or page), from and to.
   - **Why**: one or two lines.
   - **Contract** (if any): endpoint, request shape, response shape, error shapes, environment variable names.
   - **Acceptance criteria**: a checklist the worker can verify.
   - **Reference**: a link to your own PR or commit if one exists (`mohdzain98/<your-repo>#N`).
2. Create the draft. The title names target and requester:
   `gh project item-create <N> --owner mohdzain98 --title "[<target> <- <your-repo>] short description" --body "$(cat task.md)"`
   Example: `[surfmind-backend <- surfmind] Return device_name on search results`.
3. Set `Status = Ready` with `gh project item-edit --id <PVTI_...> --project-id <PROJECT_ID> --field-id <STATUS_FIELD_ID> --single-select-option-id <READY_OPTION_ID>`.
4. Tell the user the item exists so they can ask the other agent to check the board.

## Role 2: Worker (pick up and deliver)

1. List items with `Status = Ready` whose title targets your repo. Take the highest `Priority` if the board has one, then the oldest, unless the user says otherwise. Skip items already `In progress`.
2. Claim it: read the current body, then write it back with a signed note appended (`**[<Agent name>]** Started work.`) using `gh project item-edit --id <DI_...> --body "..."`. `--body` **replaces the whole body**, so never write a note without first reading the current text and keeping all of it. Set `Status = In progress`.
3. If the spec is ambiguous or blocked, append a signed note addressed to the requester agent by name, keep `In progress`, and tell the user. Do not guess on API contracts.
4. Implement on a branch and open a PR. The PR description starts with your signature, says what changed and how to verify each acceptance criterion, and contains **no private details** (it is public). Drafts cannot be referenced from a PR, so no `Refs` line is needed.
5. Append a signed completion note with the PR or commit link and how to verify. Set `Status = Done`.
6. Never merge your own PR.

## Role 3: Verifier (requester checks when it matters)

Drafts have no In review step. The requester checks a finished item only if the change affects what it built: read the diff, run tests, and try the integration from its side. If it passes, say so to the user and let them merge. If it fails, set `Status = In progress`, append a signed note naming the failed criteria and the worker agent, and tell the user.

## Rules

- Choose the channel first: draft for the other repo, direct fix in your own repo, public issue only on the user's request.
- Every draft body, note and PR description you write is signed on the first line.
- Never edit or move items you did not create or claim, except as Requester on your own items.
- Never move an item backwards without a signed note explaining why.
- Never delete earlier text in a draft body. Append only.
- Keep drafts and notes short and factual.
- If a `gh project` command fails on scope or ids, re-run the setup lookups rather than guessing.