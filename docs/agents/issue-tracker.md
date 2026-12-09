# Issue tracker: GitHub

Issues and specs for `repo-lint` live as GitHub issues on `havhje/repo-lint`. Use the `gh` CLI for all operations.

## Conventions

- **Create an issue**: `gh issue create --title "..." --body "..."`. Use a heredoc for multi-line bodies.
- **Read an issue**: `gh issue view <number> --comments`, filtering comments by `jq` and also fetching labels.
- **List issues**: `gh issue list --state open --json number,title,body,labels,comments --jq '[.[] | {number, title, body, labels: [.labels[].name], comments: [.comments[].body]}]'` with appropriate `--label` and `--state` filters.
- **Comment on an issue**: `gh issue comment <number> --body "..."`
- **Apply / remove labels**: `gh issue edit <number> --add-label "..."` / `--remove-label "..."`
- **Close**: `gh issue close <number> --comment "..."`

Infer the repo from `git remote -v`; `gh` does this automatically when run inside a clone.

Because this repository is **public**, never put organization-internal URLs, private client names, or confidential data in issue titles, bodies, or comments.

## Pull requests as a triage surface

**PRs as a request surface: no.** _(Set to `yes` if this repo treats external PRs as feature requests; `/triage` reads this flag.)_

When set to `yes`, PRs run through the same labels and states as issues, using the `gh pr` equivalents:

- **Read a PR**: `gh pr view <number> --comments` and `gh pr diff <number>` for the diff.
- **List external PRs for triage**: `gh pr list --state open --json number,title,body,labels,author,authorAssociation,comments` then keep only `authorAssociation` of `CONTRIBUTOR`, `FIRST_TIME_CONTRIBUTOR`, or `NONE` (drop `OWNER`/`MEMBER`/`COLLABORATOR`).
- **Comment / label / close**: `gh pr comment`, `gh pr edit --add-label`/`--remove-label`, `gh pr close`.

GitHub shares one number space across issues and PRs, so a bare `#42` may be either: resolve with `gh pr view 42` and fall back to `gh issue view 42`.

## When a skill says "publish to the issue tracker"

Create a GitHub issue.

## When a skill says "fetch the relevant ticket"

Run `gh issue view <number> --comments`.

## Wayfinding and blocking operations

- **Child tickets**: link implementation slices to their parent spec issue via GitHub sub-issues (`gh api --method POST repos/havhje/repo-lint/issues/<parent>/sub_issues -F sub_issue_id=<child-db-id>`) and include `## Parent` in the body.
- **Blocking**: use GitHub's **native issue dependencies** (`gh api --method POST repos/havhje/repo-lint/issues/<child>/dependencies/blocked_by -F issue_id=<blocker-db-id>`, where `<blocker-db-id>` is the blocker's numeric `.id`, _not_ `#number` or `node_id`), plus a `## Blocked by` section in the body.
- **Frontier query**: list open issues labelled `ready-for-agent`, drop any with `issue_dependencies_summary.blocked_by > 0` or an assignee; work unblocked tickets in dependency order (parallelizing independent frontier tickets via git worktrees when safe).
- **Claim**: `gh issue edit <n> --add-assignee @me` before starting work.
- **Resolve**: link the implementing commit or PR in a closing comment and close the ticket once verified green.
