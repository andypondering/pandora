# Report: agents in a clone of their own

Most coding agents work in the user's checkout, and they carry that habit into a sandbox
that gives them a clone of their own, as Pandora does. Told "your branch is behind
'origin/main' by 3 commits", such an agent asks the user to pull, although the clone that is
behind is the agent's, and only the agent can update it. This report shows an instruction
that fixes it and how other tools handle the same situation.

## Quick ref: Tell your agent

Add this to the agent's instruction file (`AGENTS.md`, `CLAUDE.md`, ...). In Pandora, keep
the file on your host and link it into the container:
[agents.md](../how-to/agents.md#your-agent-settings).

```markdown
## Session start (do this first, before any skill or task)
1. `git fetch origin`
2. For each local branch with an `origin/<name>` counterpart:
   - Skip it if another worktree has it checked out.
   - If it has uncommitted tracked changes or commits not on origin, stop and ask.
   - Otherwise move it to `origin/<name>` (`reset --hard` if checked out here, else `branch -f`).
   Untracked files don't count as changes.
```

- The agent updates its own branches and asks only when that would drop work: its own
  commits or uncommitted changes.
- In Pandora, the agent's `git fetch origin` reaches your repo only during a session
  ([git.md](git.md#the-agents-origin)), which is when the agent reads its instructions.
- "Another worktree" means a worktree in the agent's clone, not one of yours.

## Why agents misread their own clone

- **The shared tree is the common case.** IDE agents, CLI agents started in a checkout, and
  worktree tools all edit the user's files. There, a branch behind `origin` is the user's to
  update, and asking is the right call.
- **Cloud agents are never behind.** Codex, Jules and Copilot start each task from a fresh
  checkout of the branch the user picked, so a stale clone doesn't come up.
- **A long-lived clone is rare.** A clone that persists across sessions, owned by the agent,
  falls between the two, and its owner is the one thing `git status` doesn't say. Without
  an instruction, the agent assumes the common case.

## Limits

- **An instruction is advice.** An agent can still ignore it; the snippet makes the right
  move routine, it doesn't enforce it.
- **It runs at session start.** Commits you make during a session reach the agent when it
  next fetches: ask it to "pull my latest changes".
- **Pandora doesn't add the instruction itself.** Two ways it could, each with a cost:
  - Append it to each agent's prompt (Claude Code: `--append-system-prompt-file`, which adds
    to your own text). Still advice, and each agent needs its own way in.
  - Refresh the clone at session start, before the agent runs, as Codex does when it resumes
    a cached container. Not advice, but it moves the agent's branches, which Pandora otherwise
    never does: a `git push pandora` updates only the agent's `origin/*`
    ([git.md](git.md#quick-ref-common-tasks)).

## Alternatives' solutions

No tool surveyed tells its agent how its clone relates to the user's repo. Tools with a
fresh clone per task don't need to; tools with a long-lived clone leave it to the user.
Full comparison of the projects surveyed: [alternatives.md](alternatives.md).

| Tool | The agent's clone | How it stays current | What the agent is told |
|---|---|---|---|
| Codex cloud | a container per task, cached up to 12 hours | checks out the task's branch; on resume, checks it out again and runs an optional maintenance script | `AGENTS.md`, project and global; nothing on the clone |
| Jules | a VM per task | cloned per task, on the branch the user picks | `AGENTS.md` |
| Copilot coding agent | a cloud environment per task | works on the repository and branch the user provides | custom instructions; a dotfiles repo in cloud sandboxes |
| Docker Sandboxes (`sbx`), clone mode | long-lived clone; the host repo read-only at `/run/sandbox/source` | the host's remotes are copied in; `clone.originFromSource` points `origin` at the read-only mount | nothing; its docs suggest writing your own instructions |
| container-use | an environment per task, on its own branch | the tool runs git for the agent | ships `rules/agent.md` for users to append to their instruction file |
| Sandbox in arXiv 2607.02389 | the agent clones a read-only mount of the host repo | `origin` is the mount, so a fetch sees the host's commits | nothing: the paper treats prompts as advisory and relies on constraints |
| agenc | a copy of a library clone per mission | the library clone is refetched when older than 24 hours | nothing; issue #19 proposes telling the agent at start |

## Sources

[Codex cloud environments](https://learn.chatgpt.com/docs/environments/cloud-environment),
[Codex AGENTS.md](https://learn.chatgpt.com/docs/agent-configuration/agents-md),
[Jules getting started](https://jules.google/docs),
[About Copilot coding agent](https://docs.github.com/en/copilot/concepts/agents/coding-agent/about-coding-agent),
[sbx Git workflows](https://docs.docker.com/ai/sandboxes/workflows/git/),
[Docker blog: where should your code live in a Docker Sandbox?](https://www.docker.com/blog/docker-sandbox-code-checkout-workflows/),
[container-use agent rules](https://github.com/dagger/container-use/blob/main/rules/agent.md),
[Steerability via constraints (arXiv 2607.02389)](https://arxiv.org/abs/2607.02389),
[agenc issue #19](https://github.com/mieubrisse/agenc/issues/19),
[Claude Code CLI reference](https://code.claude.com/docs/en/cli-reference).
