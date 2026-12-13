# `agentgate doctor`

Checks that a repository's AgentGate setup can't be bypassed quietly. It is read-only: it reads
files, runs `git` read commands and, unless `--offline`, read-only `gh` calls.

```
agentgate doctor [--repo PATH] [--config PATH] [--json] [--offline]
```

- `--repo`: the repository (default: current directory).
- `--config`: the gate config, relative to `--repo` unless absolute (default `agentgate.yaml`).
- `--json`: machine output (`{"repo", "config", "ok", "gaps", "checks": [{"id", "status", "summary", "fix"}]}`).
- `--offline`: don't ask GitHub; the required-check check is skipped.

Exit codes: **0** no gap, **1** at least one gap, **2** usage error. Each check prints `PASS`,
`GAP` (with a one-line fix) or `SKIP` (with the reason).

## Checks

| id | PASS when |
|---|---|
| `config` | the config loads the way `agentgate run` loads it (environment ignored). |
| `judge-pinned` | `judge.model` is an exact id (not `latest`, `*-latest`, `*:latest`), `judge.version` is set, `judge.temperature` is 0 (or missing, which means 0); or `judge: none`. Read from the raw YAML, so it works when the config doesn't load. |
| `dataset-stable` | every `dataset` / `security_suite` file is inside the repo, tracked by git, has no uncommitted changes, and `.gitattributes` applies no line-ending conversion to it (`text`, `text=auto`, `eol=...`; checked with `git check-attr`). Otherwise its sha256 differs between checkouts and baselines stop matching. |
| `codeowners` | the first of `.github/CODEOWNERS`, `CODEOWNERS`, `docs/CODEOWNERS` (GitHub's order) gives an owner to every workflow file, to a new file in `.github/workflows/`, to the config and to the datasets. GitHub's rules: last match wins; a pattern without owners removes ownership. |
| `workflow-safety` | no workflow combines `pull_request_target` with secrets (`${{ secrets.* }}`, `secrets: inherit`) or with a checkout of the PR head (`actions/checkout` with `ref: github.event.pull_request.head.*`, `git fetch/checkout` of the head, `gh pr checkout`). A workflow that doesn't parse is a gap. |
| `workflow-runs-gate` | some workflow uses the AgentGate action (`uses:` containing `agentgate`, or a local action that runs `agentgate run`) or runs `agentgate run` / `agentgate ci-publish`. |
| `required-check` | a status check named `AgentGate` is required on the default branch, by classic branch protection or by a ruleset (`gh api repos/{o}/{r}/branches/{b}/protection` and `.../rules/branches/{b}`). |

`required-check` is SKIP, never GAP, when `gh` is missing, not authenticated, times out, or GitHub
won't show the rules (403/404: reading branch protection needs admin access). It is a GAP only
when GitHub answered and `AgentGate` isn't required, including a 404 "Branch not protected" with
no ruleset requiring it.

What doctor can't see: whether the CODEOWNERS owners have write access, whether "Require review
from Code Owners" is on, and a local `core.autocrlf` setting.

## Safety

Repository files are untrusted: only files inside the repository are read (symlinks out are
refused), each at most 1 MB; YAML is loaded with the safe loader and walked with a node budget;
no repository code runs. `git` and `gh` run with argv lists (no shell), a 20 s timeout, literal
pathspecs and `core.fsmonitor=false`.
