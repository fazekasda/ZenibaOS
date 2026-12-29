# Working on ZenibaOS with Claude

Follow [AGENTS.md](AGENTS.md) for repository-wide build, hardware and Git instructions. For V1 work, select assignments from the [implementation plan](docs/v1-implementation-plan.md) and follow the [delegated implementation procedure](AGENTS.md#delegated-implementation).

- As an implementation subagent, work in your own checkout on your own task branch. Deliver a pull request with its head commit and verification results.
- As the independent review subagent, review another author's PR against its task and report findings or approval for the specific head.
- As the main agent, assign ready work, commission two separate reviewers from two model families as [AGENTS.md](AGENTS.md#delegated-implementation) says, verify the PR yourself and merge after findings are resolved and checks pass.
