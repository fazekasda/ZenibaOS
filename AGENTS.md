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
