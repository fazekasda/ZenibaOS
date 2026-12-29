# Working on ZenibaOS

These instructions apply throughout the repository. Read [CONTRIBUTING.md](CONTRIBUTING.md) for the developer workflow and [the project brief](docs/project-brief.md) before changing firmware behavior.

## Workspace and Git

- Start by checking `git status --short --branch` and reading the affected files. Preserve existing work, including untracked project documents. Work on a topic branch for changes intended for a pull request.
- Keep agent-only material outside the checkout, for example in a temporary directory. If local tools need notes inside the checkout, use the ignored `.agent-local/` directory. Do not commit prompts, transcripts, handoffs or personal task logs. Write shared hardware findings, design decisions and reproduction steps for human contributors under `docs/`.
- Stage explicit paths. Inspect the staged diff and run `git diff --cached --check` before committing. Keep each commit focused and give it an imperative subject describing the change.
- Preserve published history. Push, open a pull request, merge, tag or publish a release when the maintainer requests that operation. Never commit credentials, device backups or generated firmware artifacts.

## Operating procedure

1. Identify the board and the intended behavior. Tufty 2350 is the first target. Check stock firmware assumptions against the references in the hardware study.
2. Use the locked Nix environment. Keep CMake and Cargo usable through the documented local build commands. Pin new build inputs so a sandboxed build can run without fetching dependencies during compilation.
3. For firmware or build changes, run `nix build` and `nix flake check`. Add new flake source files to Git's index so Nix can see them. Record the command and error if a check cannot run.
4. Distinguish an inspected artifact from a test on retail hardware. Flash a physical badge only on an explicit request. Identify the board and image, preserve user files, and report which behavior was observed.
5. Update public documentation when commands, interfaces or accepted decisions change. In the handoff, state what changed, what was tested and what still needs hardware evidence.

Work under `rust/`, the [all-Rust experiment](docs/rust-port-plan.md), uses `rust/check` in place of `nix build` and `nix flake check`. Run its unit tests with `rust/check test` and MicroPython's suite with `rust/suite`. Run its image in the emulator, with `rust/boot-check`, only for a task that names it, and not on a badge without the maintainer's request. Say what ran. For what the emulator does not reach, say "compiled, not run" where that is still true. Its image is built with Cargo in the shell of `rust/flake.nix`, so the rule about sandboxed builds applies only to a release of it.

## Pull request reviews

Every pull request needs two independent reviews before it is merged, also outside the delegated workflow below.

- The two reviewers come from two different model families. For now the reviewers are Claude Opus 5.6 and GPT 6.2 Sol.
- Neither reviewer is the author. Neither sees the other report before giving their own.
- Both approve the same head commit. After a fix or a resolved conflict, both review the new head.
- If one of the two models is not available, the pull request waits. Tell the maintainer and do not choose another model.

## Delegated implementation

Use the [V1 task plan](docs/v1-implementation-plan.md) to assign work. When the maintainer requests implementation through this workflow, the assignment includes pushing each task branch, opening its PR, independent review and merge by the main agent. A request to plan or review alone does not start implementation. Physical flashing, tagging and publishing still require their own maintainer request.

1. **Main agent assigns.** Choose a ready task whose prerequisites have merged and whose hardware gates have passed. Give one implementation subagent the task ID, target branch, starting commit, owned files or interfaces, acceptance cases and required evidence. Default to current upstream `main`. Coordinate shared interfaces before dispatching concurrent tasks. Split an oversized task into independently reviewable changes and record their dependency order in the assignment.
2. **Author isolates the work.** Use a separate checkout or worktree and a unique topic branch such as `v1/P03-supervisor` for every implementation assignment. Verify the branch, base and clean status before editing. Never switch branches underneath another agent, edit its checkout, or push directly to the target branch. Bring prerequisite changes in through their merged base.
3. **Author delivers a PR.** Follow the operating procedure above, commit and push the task branch, then open one PR against the assigned target. Include the task ID, behavior and interface changes, acceptance results, commands, board/image evidence and any outstanding gate. Return the PR URL and head commit to the main agent. A local diff or branch alone is an incomplete handoff.
4. **Main agent commissions two independent reviews.** Choose them as [Pull request reviews](#pull-request-reviews) says. Give each reviewer the PR, base and head commit, task criteria and relevant design references. Each reviewer inspects the actual diff, tests and evidence, checks regressions and scope, and reports blocking findings with locations or an explicit approval for that head. The reviewers leave fixes to the author and the merge to the main agent.
5. **Main agent integrates.** Read the PR and both reviews, verify task acceptance and required checks, and return findings to the author for fixes on the same branch. After fixes or conflict resolution, obtain both reviews again and passing checks on the updated head. Confirm the current PR head matches the commit that both reviewers approved, then merge the PR into its target. Record the merge and any pending hardware gate in the PR before dispatching dependent tasks. If checks, review, branch protection or required evidence block integration, report the blocker and keep the PR open.
