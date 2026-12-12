---
name: review
description: Run the independent fresh-context review of the current branch, with the reviewer and security-reviewer subagents in parallel, and print a combined verdict ready for the PR body's "Reviewer verdict" section.
---

# Independent review

Optional argument: a base ref (default `origin/main`; the agents fall back to `main`).

## Steps

1. Determine the base ref (the argument, else `origin/main`) and the current branch name with `git branch --show-current`.
2. Dispatch both agents **in parallel**, as two Agent calls in a single message: `fde-harness:reviewer` and `fde-harness:security-reviewer`. Give each only the base ref and the branch name, for example `Review branch <branch> against base <base>.` Do not paste the conversation, your reasoning or your own opinion of the code. Each agent needs a fresh context.
3. Read each reply. Each must begin with a `VERDICT:` line. If one does not, treat that reviewer as `unsure` and add a finding saying the output was malformed.
4. Combine the verdicts:
   - any `not-done` gives `not-done`
   - else any `unsure` gives `unsure`
   - else `approve`
5. Print one block, with nothing else around it:

```
VERDICT: <combined>

reviewer:
<its finding lines, or "no findings">

security-reviewer:
<its finding lines, or "no findings">
```

Keep the finding lines verbatim in the contract format `- [high|medium|low] path:line: problem (rule: specs/000 #N | spec: specs/NNN §x)`.

## Limits

This skill never edits files, commits or pushes. The author of the code does not overrule a `not-done`; fix the findings and run the review again.
