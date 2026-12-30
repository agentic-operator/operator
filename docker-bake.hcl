# Every image of ours, and what each build may see: an app's own directory, and the shared parts
# its pyproject.toml declares ([tool.agentic] parts), each a named context. Nothing else
# (docs/DESIGN.md#build-and-release). tests/test_isolation.py holds this file to those
# declarations, through `docker buildx bake --print`.
#
#   docker buildx bake                       the images, at the same time
#   docker buildx bake runner-claude-agent   one
#   docker buildx bake tests                 every app's and part's tests and mypy, each in its image

variable "REGISTRY" {
  default = "ghcr.io/agentic-operator"
}

variable "TAG" {
  default = "dev"
}

variable "VERSION" {
  default = "0.0.0+unknown"
}

# "gha" in CI: each target reads and writes a scope of the GitHub Actions cache of its own, so the
# app jobs, built at the same time, never overwrite each other's, and the e2e job reads theirs.
variable "CACHE" {
  default = ""
}

function "cache_from" {
  params = [scope]
  result = CACHE == "gha" ? ["type=gha,scope=${scope}"] : []
}

function "cache_to" {
  params = [scope]
  result = CACHE == "gha" ? ["type=gha,mode=max,scope=${scope}"] : []
}

group "default" {
  targets = ["apps"]
}

group "apps" {
  targets = ["operator", "receiver", "broker", "runner-claude-agent"]
}

group "tests" {
  targets = ["operator-test", "receiver-test", "broker-test", "runner-claude-agent-test",
             "common-test", "kube-test", "providers-test"]
}

# What the end-to-end suite runs: the images, its driver and its mocks.
group "e2e" {
  targets = ["apps", "dev", "mocks"]
}

# The live run's: GitLab CE and the real model stand in for the mocks.
group "live" {
  targets = ["apps", "dev"]
}

# What every image of ours has at /licenses (docs/DESIGN.md#license-and-notices): these three files
# of the repository's root, and nothing else of it.
target "notices" {
  context           = "."
  dockerfile-inline = <<EOT
FROM scratch
COPY LICENSE NOTICE THIRD_PARTY_NOTICES /
EOT
}

target "operator" {
  context = "operator"
  contexts = {
    common    = "shared/common"
    kube      = "shared/kube"
    providers = "shared/providers"
    notices   = "target:notices"
  }
  target     = "runtime"
  args       = { VERSION = VERSION }
  tags       = ["${REGISTRY}/operator:${TAG}"]
  cache-from = cache_from("operator")
  cache-to   = cache_to("operator")
}

target "operator-test" {
  context = "operator"
  contexts = {
    common    = "shared/common"
    kube      = "shared/kube"
    providers = "shared/providers"
    notices   = "target:notices"
    policy    = "deploy/chart/agentic-operator/files/policy"
  }
  target     = "test"
  cache-from = cache_from("operator-test")
  cache-to   = cache_to("operator-test")
}

target "receiver" {
  context = "receiver"
  contexts = {
    common    = "shared/common"
    kube      = "shared/kube"
    providers = "shared/providers"
    notices   = "target:notices"
  }
  target     = "runtime"
  args       = { VERSION = VERSION }
  tags       = ["${REGISTRY}/receiver:${TAG}"]
  cache-from = cache_from("receiver")
  cache-to   = cache_to("receiver")
}

target "receiver-test" {
  context = "receiver"
  contexts = {
    common    = "shared/common"
    kube      = "shared/kube"
    providers = "shared/providers"
    notices   = "target:notices"
  }
  target     = "test"
  cache-from = cache_from("receiver-test")
  cache-to   = cache_to("receiver-test")
}

target "broker" {
  context = "broker"
  contexts = {
    common    = "shared/common"
    kube      = "shared/kube"
    providers = "shared/providers"
    notices   = "target:notices"
  }
  target     = "runtime"
  args       = { VERSION = VERSION }
  tags       = ["${REGISTRY}/broker:${TAG}"]
  cache-from = cache_from("broker")
  cache-to   = cache_to("broker")
}

target "broker-test" {
  context = "broker"
  contexts = {
    common    = "shared/common"
    kube      = "shared/kube"
    providers = "shared/providers"
    notices   = "target:notices"
  }
  target     = "test"
  cache-from = cache_from("broker-test")
  cache-to   = cache_to("broker-test")
}

target "runner-claude-agent" {
  context    = "runner-claude-agent"
  contexts   = { common = "shared/common", notices = "target:notices" }
  target     = "runtime"
  args       = { VERSION = VERSION }
  tags       = ["${REGISTRY}/runner-claude-agent:${TAG}"]
  cache-from = cache_from("runner-claude-agent")
  cache-to   = cache_to("runner-claude-agent")
}

target "runner-claude-agent-test" {
  context    = "runner-claude-agent"
  contexts   = { common = "shared/common", notices = "target:notices" }
  target     = "test"
  cache-from = cache_from("runner-claude-agent-test")
  cache-to   = cache_to("runner-claude-agent-test")
}

target "common-test" {
  context    = "shared/common"
  target     = "test"
  cache-from = cache_from("common-test")
  cache-to   = cache_to("common-test")
}

target "kube-test" {
  context    = "shared/kube"
  contexts   = { common = "shared/common" }
  target     = "test"
  cache-from = cache_from("kube-test")
  cache-to   = cache_to("kube-test")
}

target "providers-test" {
  context    = "shared/providers"
  contexts   = { common = "shared/common" }
  target     = "test"
  cache-from = cache_from("providers-test")
  cache-to   = cache_to("providers-test")
}

# The end-to-end suite's driver: the dev image, which installs everything (docker/dev.Dockerfile).
target "dev" {
  context    = "."
  dockerfile = "docker/dev.Dockerfile"
  tags       = ["agentic-operator-dev:${TAG}"]
  cache-from = cache_from("dev")
  cache-to   = cache_to("dev")
}

# The end-to-end suite's stand-ins for GitLab and the model (e2e/mock); never published.
target "mocks" {
  context    = "."
  dockerfile = "e2e/mock/Dockerfile"
  tags       = ["agentic-e2e-mocks:${TAG}"]
  cache-from = cache_from("mocks")
  cache-to   = cache_to("mocks")
}
