# Listing AgentGate on the GitHub Marketplace

The Marketplace only lists actions whose `action.yml` is at the root of a public repository with no workflow files. AgentGate's action lives in `action/` here, next to the code it runs. So the listing is a second, tiny repository, `romit-23/agentgate-action`, whose root `action.yml` forwards every input to `romit-23/AgentGate/action@<tag>`. There is one implementation, in this repository.

The files for that repository are in [`marketplace/agentgate-action/`](../marketplace/agentgate-action/): `action.yml`, `README.md`, `LICENSE`. `tests/unit/test_marketplace_action.py` keeps the wrapper's inputs, defaults and outputs identical to `action/action.yml`, checks that each one is forwarded, and checks that the pinned tag matches the package version.

## Owner steps (done 2026-12-05)

**Live:** https://github.com/marketplace/actions/agentgate-release-gate. `romit-23/agentgate-action` has the three files, tags `v0.1.0`, `v0.2.0`, `v0.3.0` and `v0` (on v0.3.0), and releases v0.1.0 (2026-12-05), v0.2.0 (2026-12-06, adds `dashboard-url`) and v0.3.0 (2026-12-21, Latest, adds `require-llm-key`) published to the Marketplace (categories Continuous integration, Testing). The first publish was refused because the description was over 125 characters; `tests/unit/test_marketplace_action.py` now checks that limit.

The steps, as they were done:

1. **Tag this repository** so the wrapper has something to point at: `v0.1.0` on main. That tag also starts `release.yml` and `deploy.yml`, each waiting for its own approval (docs/deploy.md); reject what you don't want yet.
2. **Account:** two-factor authentication on, and the GitHub Marketplace Developer Agreement accepted (asked for on the first publish).
3. **Name:** the listing name (`name:` in the wrapper, "AgentGate release gate") must not match an existing Marketplace action, user or organization. Search the Marketplace first and rename if needed.
4. **Create `romit-23/agentgate-action`** (public), copy in the three files from `marketplace/agentgate-action/`, commit, and push. Add no workflow files: the Marketplace rejects repositories that have them.
5. **Release it:** create a release `v0.1.0` and tick "Publish this Action to the GitHub Marketplace". Pick categories (Continuous integration, Testing). Optionally move a `v0` tag along with each release.
6. **Try it end to end:** use `romit-23/agentgate-action@v0.1.0` from a branch PR in a repository with an agent (see the wrapper README's usage). It can't be tested before the tag exists.

## New versions

Tag this repository (`v0.1.1`, …), update the `uses: romit-23/AgentGate/action@…` line and the version in the wrapper, copy it over and release the wrapper with the same tag. The test fails if the wrapper's tag and `pyproject.toml`'s version disagree.

**0.2.0:** adds the `dashboard-url` input (website phase 3), which only `action/action.yml` from v0.2.0 understands, so the wrapper's `uses:` line pins `v0.2.0`. Release order: tag `v0.2.0` here (PyPI through `release.yml`), then copy the three files to `romit-23/agentgate-action`, tag `v0.2.0`, move `v0`, and publish release v0.2.0 to the Marketplace. Never copy the wrapper ahead of the tag it pins.

**0.3.0:** adds the `require-llm-key` input (judge-free mode, `judge: none`), which only `action/action.yml` from v0.3.0 understands, so the wrapper pins `v0.3.0`. Same release order: tag `v0.3.0` here, wait for `release.yml` to publish to PyPI, then copy the three files to `romit-23/agentgate-action`, tag `v0.3.0`, move `v0`, and publish release v0.3.0 to the Marketplace.

**0.3.1:** tagged on 2026-12-22 but never published: its `release.yml` run was not approved, and the wrapper stayed at v0.3.0. It had no code or input changes, only the new PyPI description, which 0.4.0 includes.

**0.4.0:** adds the `agentgate inspect-compare` command and the `inspect` extra. No change to `action/` or its inputs. The wrapper pins `v0.4.0` because the test requires it to match the package version. Before tagging, reject the 0.3.1 run that is still waiting for approval: it holds the `release` concurrency group, so a new run would queue behind it. Then the same release order: tag `v0.4.0` here, wait for `release.yml` to publish to PyPI, then copy the three files to `romit-23/agentgate-action`, tag `v0.4.0`, move `v0`, and publish release v0.4.0 to the Marketplace.

## Using the action from this repository directly

`uses: romit-23/AgentGate/action@v0.4.0` works as well, without the Marketplace. It's the same action.
