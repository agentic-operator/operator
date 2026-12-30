# Contributing

Bug reports, ideas and changes are welcome. One person reviews them, as time allows. The project itself
is built with AI help.

- **A security hole** goes where [SECURITY.md](SECURITY.md) says, not into an issue.
- **For more than a small fix, open an issue first**, and say what you want to change and why.
  [docs/DESIGN.md](docs/DESIGN.md) says why things are the way they are, and the README's
  [Not built](README.md#not-built) what is left out on purpose.
- The [code of conduct](CODE_OF_CONDUCT.md) holds for everyone.

## What you need

Docker, with Buildx and Compose, and [Task](https://taskfile.dev), version 3. Lint, types, tests and
builds all run in containers, so nothing else goes on your machine. Two tasks use tools of your own:
`task helm-lint` your Helm, `task crds-apply` your `kubectl`. The end-to-end suite wants Docker to have
6 GiB of memory.

## What is where

| Directory | Holds |
|---|---|
| `operator/`, `receiver/`, `broker/`, `runner-claude-agent/` | the apps, each with its own Dockerfile, `pyproject.toml` and tests |
| `shared/` | what two apps or more use: `common`, `kube`, `providers`. An app takes only the parts its `pyproject.toml` declares |
| `deploy/` | the chart, with the CRDs and the decision policy; the examples the README shows |
| `tests/` | the tests that need two apps, the chart or the docs, and the decision policy's |
| `e2e/` | the end-to-end suite: `scenarios/`, and the mocks they run against |

`docker-bake.hcl` builds every image. No code slips from one app into another, and
[Build and release](docs/DESIGN.md#build-and-release) says how that is held.

## Build and test

| Task | Does |
|---|---|
| `task ci` | what CI runs on every push, but for the chart's lint (`task helm-lint`): lint, types, every test but the end-to-end ones, the images and the check of what each holds |
| `task e2e` | the end-to-end suite: the product on a throwaway k3s, with a mocked tracker, code host and model. CI runs it after `task ci`. Pytest arguments go after `--`: `task e2e -- -k s04` |
| `task test` | the top-level tests (`pytest`) and the policy's (`opa test`) |
| `task test-apps` | each app's and shared part's tests and types, each in its own image, all at once; `task test-apps -- runner-claude-agent-test` runs one |
| `task lint`, `task fmt`, `task typecheck` | ruff; mypy in each app and part, and on the end-to-end suite |
| `task build` | the images, all at once; `task build -- runner-claude-agent` builds one |
| `task check-images` | that each image `task build` made holds its app's code and its parts', nothing else of ours, and license notices that are true of it: check 4 in the code and the design |
| `task policy-check`, `task policy-diagram` | check a flow; draw the default flow's diagram again |
| `task crds-apply` | apply the CRDs to the cluster in your kubeconfig |
| `task helm-lint` | lint the chart |

To install from a checkout, run the README's [`helm install`](README.md#install-the-chart) with
`deploy/chart/agentic-operator` in place of the `oci://` address, and `--set image.tag=<version>` in
place of `--version`: a checkout's chart has a version no image has. For images of your own, add
`--set image.registry=<yours>`.

## What a change needs

- **A test that fails without it.** Take your change out, run the test, and see it fail for the reason
  you meant. Use the values people use, not convenient ones.
- **Its documentation, in the same commit**: the README for what a user has to know, the CRD's field
  description, [docs/UPGRADING.md](docs/UPGRADING.md) for what an upgrade asks of them,
  [docs/DESIGN.md](docs/DESIGN.md) for why. `tests/test_docs.py` holds much of the README to the code.
- **An end-to-end scenario, or a word on why not.** `e2e/scenarios` is for what the other tests cannot
  see: the chart, the permissions, the network, the parts talking to each other.
- **No field that does nothing.** A setting that is accepted and ignored is worse than none.
- **Exact versions** for anything you add: a package, an image, an action.
- **Your sign-off.** `git commit -s` adds a `Signed-off-by` line with your name and address. With it you
  certify the [Developer Certificate of Origin](https://developercertificate.org): that you may give
  this work to the project, under [its license](LICENSE). GitHub's `noreply` address will do.

`task ci`, `task helm-lint` and `task e2e` all pass before a change is merged.

## For maintainers

- **The live run**, `task e2e-live`, is the end-to-end suite on GitLab CE with a GitLab Runner and the
  real model: on demand, under 1 USD of a spend-limited `ANTHROPIC_API_KEY` exported in your shell. On
  GitHub it is the manual `e2e-live` workflow. It needs an `e2e-live` environment that holds such a key
  as its one secret, with required reviewers, so that each run waits for approval.
- **A release** is a `v<version>` tag. The release workflow runs what CI runs, builds and publishes the
  images and the chart, and takes the tag's section of docs/UPGRADING.md for its notes: write that
  section first.
