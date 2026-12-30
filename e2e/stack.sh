#!/bin/sh
# The end-to-end stack's lifecycle, for Task (task e2e, task e2e-live). Runs nothing on the
# host but docker. Usage: e2e/stack.sh preflight|build|up|down [mocked|live]
#
#   preflight  fail at once when Docker has less memory than E2E_MIN_MEMORY_GIB (default 6)
#   build      the images from the working tree, tagged e2e, all at once through the bake file
#              (docker-bake.hcl) -- unless E2E_BUILD=false (CI builds them itself, with its cache)
#   up         a clean stack: the images there, or it says which to build; whatever an
#              earlier run of either profile left taken down first; then k3s Ready and every
#              image the chart runs in its containerd
#   live-gitlab  (live) GitLab answering, then a token for its root, made here and never
#              printed, in out/e2e/live/root-token. The root's password is GitLab's own random
#              one, in the container only
#   live-runner  (live) the GitLab Runner registered with the shell executor, with the token
#              e2e.live.gitlab_ce made
#   down       the logs into out/e2e/<profile>/, then everything taken down
set -eu

command=$1
profile=${2:-mocked}
E2E_NET=${E2E_NET:-172.31.250}
# S29's fetched host's network (e2e/compose.yaml): at an address no private range holds.
E2E_OUTSIDE_NET=${E2E_OUTSIDE_NET:-11.250.0}
export E2E_NET E2E_OUTSIDE_NET E2E_PROFILE="$profile"
compose="docker compose -p agentic-e2e -f e2e/compose.yaml"
out="out/e2e/$profile"
registry=ghcr.io/agentic-operator
runner=$registry/runner-claude-agent
images="$registry/operator:e2e $registry/receiver:e2e $registry/broker:e2e $runner:e2e"
# The makers' own, at the chart's builds (tests/test_policy_tooling.py, tests/test_chart_gateway.py).
opa=openpolicyagent/opa:1.23.3-static
gateway=cr.agentgateway.dev/agentgateway:v1.8.1@sha256:d6298255637ec9712b02287d7eb097dc419dd2093b0946567714b51838b9b695
# Taking down names every profile: a stack an interrupted run of the other profile left must go
# too, or its GitLab CE eats the memory this run counted on.
everything="--profile mocked --profile live --profile driver"

case $command in
preflight)
  need=${E2E_MIN_MEMORY_GIB:-6}
  have=$(docker info --format '{{.MemTotal}}')
  if [ "$have" -lt $((need * 1073741824)) ]; then
    echo "Docker has $((have / 1073741824)) GiB of memory; the e2e stack needs ${need} GiB" \
      "(E2E_MIN_MEMORY_GIB). Give Docker more memory, or lower it at your own risk." >&2
    exit 1
  fi
  ;;
build)
  if [ "${E2E_BUILD:-true}" = false ]; then exit 0; fi
  # The images, the driver and, for the mocked profile, the mocks: one bake, at once.
  if [ "$profile" = mocked ]; then group=e2e; else group=live; fi
  REGISTRY=$registry TAG=e2e docker buildx bake --load --progress=quiet "$group" >/dev/null
  ;;
up)
  needed="$images agentic-operator-dev:e2e"
  if [ "$profile" = mocked ]; then needed="$needed agentic-e2e-mocks:e2e"; fi
  for image in $needed; do
    if ! docker image inspect "$image" >/dev/null 2>&1; then
      echo "$image is not built: task e2e builds it, unless E2E_BUILD=false" >&2
      exit 1
    fi
  done
  # shellcheck disable=SC2086
  $compose $everything down -v --remove-orphans >/dev/null 2>&1 || true
  # The driver writes as root, and on Linux the user cannot remove what it left.
  mkdir -p out/e2e
  docker run --rm -v "$PWD/out/e2e:/e2e" --entrypoint rm agentic-operator-dev:e2e -rf "/e2e/$profile"
  mkdir -p "$out/k3s"
  # The run's own CA and S29's fetched host's certificate (e2e/mock/pki.py): the host serves
  # it, the fetch scenario's runner image trusts the CA.
  docker run --rm -v "$PWD:/work" -w /work agentic-operator-dev:e2e \
    python -m e2e.mock.pki "$out/pki" "$E2E_OUTSIDE_NET.20" >/dev/null
  if [ "$profile" = mocked ]; then services="k3s model fetch gitlab-1 gitlab-2"; else services="k3s gitlab gitlab-runner"; fi
  # shellcheck disable=SC2086
  if ! $compose --profile "$profile" up -d $services; then
    echo "The e2e stack did not start. If Docker says the address pool overlaps, set E2E_NET" \
      "to a free /24 prefix (now $E2E_NET)." >&2
    exit 1
  fi
  waited=0
  until $compose exec -T k3s kubectl get nodes 2>/dev/null | grep -q ' Ready'; do
    waited=$((waited + 2))
    if [ $waited -gt 180 ]; then echo "k3s was not Ready after 180 s" >&2; exit 1; fi
    sleep 2
  done
  # The model gateway's by its digest, as the chart names it, so pulled by k3s itself: the archive
  # docker save makes gives an image another digest. Beside the rest; waited for below.
  $compose exec -T k3s crictl pull "$gateway" >/dev/null &
  pulling=$!
  docker image inspect "$opa" >/dev/null 2>&1 || docker pull -q "$opa" >/dev/null
  # S24's and S25's runtimes (e2e/fixtures.py): the runner under a name of its own, and one that
  # says it is of an older release, as an image built FROM an older runner does.
  docker tag "$runner:e2e" "$runner:e2e-named"
  printf 'FROM %s\nENV AGENTIC_OPERATOR_VERSION=0.0.1-older\n' "$runner:e2e" |
    docker build -q -t "$runner:e2e-older" - >/dev/null
  # S29's: the runner image trusting the run's CA, which only S29's fetched host's certificate
  # is signed by -- as an admin adds a corporate CA to an image built FROM the runner.
  printf 'FROM %s\nCOPY ca.pem /etc/e2e/ca.pem\nENV NODE_EXTRA_CA_CERTS=/etc/e2e/ca.pem\n' \
    "$runner:e2e" |
    docker build -q -t "$runner:e2e-fetch" -f - "$out/pki" >/dev/null
  runtimes="$runner:e2e-named $runner:e2e-older $runner:e2e-fetch"
  # shellcheck disable=SC2086
  docker save $images $runtimes "$opa" | $compose exec -T k3s ctr -n k8s.io images import - >/dev/null
  if ! wait "$pulling"; then echo "k3s could not pull $gateway" >&2; exit 1; fi
  ;;
live-gitlab)
  waited=0
  until $compose --profile live exec -T gitlab \
    curl -fsS -o /dev/null http://localhost/users/sign_in 2>/dev/null; do
    waited=$((waited + 5))
    if [ $waited -gt 900 ]; then echo "GitLab did not answer after 900 s" >&2; exit 1; fi
    sleep 5
  done
  token=e2e-$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')
  $compose --profile live exec -T gitlab gitlab-rails runner "
    t = User.find_by_username('root').personal_access_tokens.create!(
      scopes: ['api'], name: 'e2e', expires_at: 2.days.from_now)
    t.set_token('$token')
    t.save!" >/dev/null
  printf '%s' "$token" >"$out/root-token"
  ;;
live-runner)
  $compose --profile live exec -T gitlab-runner gitlab-runner register --non-interactive \
    --url "http://$E2E_NET.40" --token "$(cat "$out/runner-token")" --executor shell >/dev/null
  ;;
down)
  mkdir -p "$out"
  $compose --profile "$profile" logs --no-color >"$out/compose.log" 2>&1 || true
  # shellcheck disable=SC2086
  $compose $everything down -v --remove-orphans >/dev/null 2>&1 || true
  ;;
*)
  echo "usage: e2e/stack.sh preflight|build|up|live-gitlab|live-runner|down [mocked|live]" >&2
  exit 2
  ;;
esac
