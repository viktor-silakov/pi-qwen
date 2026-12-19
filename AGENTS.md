# Pi Qwen agent guide

- Read [README.md](README.md) and [the setup guide](docs/setup.md) before
  installing. Run OS, memory and disk checks on the target Mac before copying
  large files. In VS Term, verify which host executes each command.
- Keep the wrapper's pinned Pi installation separate from the user's regular
  Pi. Keep runtime packages, model weights, logs, sessions, and local settings
  out of Git.
- Use the documented context and memory overrides to tune a machine. Confirm
  startup with the wrapper's log and confirm generation with a real local
  request. Report the largest context actually tested, the input size used,
  and whether only the startup window was checked.
- `pi-qwen4` owns the server lifecycle and `qwen4-provider.ts` adapts the local
  API to Pi. Check CLI help after changing options and test the normal wrapper
  entry point after changing startup or provider behavior.

## General-purpose harness design

- Never tune prompts or harness behavior to a benchmark or an individual
  task. Improve reusable context, memory, tool execution and verification
  mechanisms. Base decisions on signals available in ordinary use.
- Keep dataset names, task IDs, fixture paths, expected answers, grader
  behavior and prior solutions out of the agent's instructions, memory and
  routing. Keep benchmark adapters and scoring separate from the agent.
  Start each trial with isolated state. Never pass hidden tests to the agent.
- Freeze prompts and unrelated settings when measuring context changes.
  Record any generic tool or instruction change as a separate variable.
  Use failures to form general hypotheses. After inspecting results, treat
  those tasks as development data. Confirm gains on previously unseen tasks
  with the policy frozen before promoting a change.

## Benchmark evaluation

- Optimize context management for verified task quality first, then successful
  tasks per hour. Compare against full history with the same tools, model,
  settings and time limits. Measure when the context policy actually changed
  the input. Report token and cache counts as diagnostics.
- Analyze both wins and failures. For every failed, timed-out, invalid or
  regressed attempt, record the expected and observed outcome, the first
  relevant divergence, and evidence from the tool trace or verifier. Link
  local artifacts in the private run report. Keep raw logs out of Git.
- Separate infrastructure failures, tool stalls, model behavior, context
  loss and verifier issues. Record the verifier reward independently from
  whether the agent finished on time. Keep the original result after a retry.
- Distinguish observations from suspected causes. If the cause is unknown,
  say so. Propose a controlled check for each hypothesis and report whether
  it reproduced the issue. Review regressions on previously passing tasks
  before adopting a change, even when the aggregate score improves.

## Sensitive data (strict)

The repository is public. Never commit host or machine names, vsterm tunnel
names, user names, real IP addresses, personal paths, e-mail addresses, tokens
or keys: not in files, file names, commit messages, or author and committer
data. This applies to code, tests, docs and examples alike.

- Use placeholders: hosts `inference-mac`, `gpu-mac`, `devbox`; user
  `user`; e-mail `user@example.com`; IPv4 only `127.0.0.1`, `0.0.0.0` and
  the RFC 5737 example ranges `192.0.2.0/24`, `198.51.100.0/24`,
  `203.0.113.0/24`; paths through `~` or `$HOME`, never `/Users/<name>`.
- Commit with the GitHub noreply address
  (`git config user.email <id>+<login>@users.noreply.github.com`).
- Enable the hooks in every clone: `git config core.hooksPath .githooks`.
  `pre-commit` and `commit-msg` replace what has a safe placeholder (IP
  addresses, home paths, e-mails, denylist entries with a replacement), re-stage
  the file and block what is left; `pre-push` blocks pushed commits that still
  contain anything. CI runs `scripts/check-sensitive --all` and `--history`
  on every push and pull request. Never skip them with `--no-verify`.
- Names no pattern can know (your machines, tunnels, accounts) go in an
  untracked denylist, `~/.config/git/sensitive-words` or
  `.git/info/sensitive-words`: one Python regex per line, optionally
  `regex ==> replacement`. Never commit a denylist.
- If something reached a pushed commit, rewrite every affected commit
  (`git filter-repo --replace-text`) and force-push only with the owner's
  consent; old commits stay reachable on GitHub until its support purges them.
