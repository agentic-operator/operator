import base64

import pytest

from agentic_operator.common import jobs


def test_build_pvc():
    pvc = jobs.build_pvc("c1", "ns", "standard", "5Gi")
    assert pvc["kind"] == "PersistentVolumeClaim"
    assert pvc["spec"]["storageClassName"] == "standard"
    assert pvc["spec"]["accessModes"] == ["ReadWriteOnce"]
    assert pvc["spec"]["resources"]["requests"]["storage"] == "5Gi"


def test_build_pvc_without_storage_class():
    pvc = jobs.build_pvc("c1", "ns", None, "1Gi")
    assert "storageClassName" not in pvc["spec"]


def test_build_job_shape():
    env = [jobs.env_secret(jobs.ENV_ANTHROPIC_API_KEY, "anthropic", "api-key")]
    job = jobs.build_job(
        name="j1",
        namespace="ns",
        image="img:tag",
        service_account="role-sa",
        workdir="/workspace",
        pvc_name="c1",
        input_secret="conv-t1-input",
        env=env,
        turn=1,
        runtime="claude-agent",
    )
    assert job["kind"] == "Job"
    pod = job["spec"]["template"]["spec"]
    assert pod["serviceAccountName"] == "role-sa"
    assert pod["restartPolicy"] == "Never"
    assert pod["volumes"][0]["persistentVolumeClaim"]["claimName"] == "c1"
    container = pod["containers"][0]
    assert container["image"] == "img:tag"
    assert container["command"] == ["agentic-runner"]
    assert container["volumeMounts"][0]["mountPath"] == "/workspace"
    names = [e["name"] for e in container["env"]]
    assert "ANTHROPIC_API_KEY" in names
    secret_env = next(e for e in container["env"] if e["name"] == "ANTHROPIC_API_KEY")
    assert secret_env["valueFrom"]["secretKeyRef"]["name"] == "anthropic"
    assert secret_env["valueFrom"]["secretKeyRef"]["key"] == "api-key"


def test_a_job_reads_its_input_from_the_secret_it_mounts():
    """The seam inside the pod: the env names the file the mount puts there, from the turn's
    Secret, read-only. A path that drifted from the mount is a runner that cannot start."""
    job = jobs.build_job(name="j1", namespace="ns", image="img", service_account=None,
                         workdir="/workspace", pvc_name="c1", input_secret="conv-t3-input", env=[],
                         turn=3, runtime="claude-agent")
    pod = job["spec"]["template"]["spec"]
    [container] = pod["containers"]
    [volume] = [v for v in pod["volumes"] if "secret" in v]
    assert volume["secret"]["secretName"] == "conv-t3-input"
    [mount] = [m for m in container["volumeMounts"] if m["name"] == volume["name"]]
    assert mount["readOnly"] is True
    env = {e["name"]: e.get("value") for e in container["env"]}
    assert env[jobs.ENV_INPUT] == f"{mount['mountPath']}/{jobs.INPUT_KEY}"


def _job(**overrides):
    args = dict(name="ws-issue-7-engineer-l1-t3", namespace="ns", image="img",
                service_account="role-engineer", workdir="/workspace", pvc_name="conv-ws-issue-7",
                input_secret="ws-issue-7-t3-input", env=[], turn=3, runtime="claude-agent")
    return jobs.build_job(**{**args, **overrides})


def test_a_runner_pod_gets_no_token_the_api_server_takes():
    """Its ServiceAccount's own token is never mounted: with it, any runner could patch any
    field of any conversation's status -- approve its own plan."""
    pod = _job()["spec"]["template"]["spec"]
    assert pod["automountServiceAccountToken"] is False


def test_a_runner_pod_holds_a_token_for_the_broker_alone_where_the_runner_reads_it():
    """The seam inside the pod: the projected token's audience is the broker's, which the
    broker reviews it for, and the file it lands in is the one the runner reads."""
    pod = _job()["spec"]["template"]["spec"]
    [volume] = [v for v in pod["volumes"] if "projected" in v]
    [source] = volume["projected"]["sources"]
    token = source["serviceAccountToken"]
    assert token["audience"] == jobs.BROKER_AUDIENCE
    assert token["expirationSeconds"] >= 600  # the least the API server issues
    [container] = pod["containers"]
    [mount] = [m for m in container["volumeMounts"] if m["name"] == volume["name"]]
    assert mount["readOnly"] is True
    assert f"{mount['mountPath']}/{token['path']}" == jobs.BROKER_TOKEN_PATH


def test_a_runner_pod_is_labelled_with_its_turn_the_broker_reads():
    """The broker takes a pod for the turn its label names, and names its runtime when it
    refuses a runner of another release; the Job watch selects on the runner label. All on the
    pod, where they are read, not only on the Job."""
    job = _job(turn=3)
    labels = job["spec"]["template"]["metadata"]["labels"]
    assert labels[jobs.LABEL_TURN] == "3"
    assert labels[jobs.LABEL_RUNTIME] == "claude-agent"
    assert all(labels[k] == v for k, v in jobs.RUNNER_LABELS.items())


@pytest.mark.parametrize("scm, shared", [("write", True), ("read", True), ("none", False)])
def test_a_role_that_may_not_reach_the_repository_gets_no_shared_volume(scm, shared):
    """The conversation's volume holds the checkout earlier turns left: for a role with no
    access to the repository, the broker refusing its fetch would protect nothing if its pod
    could read the volume. It gets a scratch volume of its own instead."""
    pod = _job(scm=scm)["spec"]["template"]["spec"]
    [work] = [v for v in pod["volumes"] if v["name"] == "work"]
    if shared:
        assert work["persistentVolumeClaim"]["claimName"] == "conv-ws-issue-7"
    else:
        assert work == {"name": "work", "emptyDir": {}}
        assert "conv-ws-issue-7" not in str(pod)


def test_a_runner_finds_the_broker_by_its_services_variables():
    """References the kubelet fills in from the variables Kubernetes sets for a Service, by its
    name and its named port, so the pod needs no DNS."""
    env = {e["name"]: e["value"] for e in jobs.broker_env("agentic-operator-broker")}
    assert env == {
        jobs.ENV_BROKER_HOST: "$(AGENTIC_OPERATOR_BROKER_SERVICE_HOST)",
        jobs.ENV_BROKER_PORT: "$(AGENTIC_OPERATOR_BROKER_SERVICE_PORT_HTTP)",
        # Its web-fetch proxy (release 3): the CLI's HTTPS_PROXY.
        jobs.ENV_BROKER_FETCH_PORT: "$(AGENTIC_OPERATOR_BROKER_SERVICE_PORT_FETCH)",
    }


def test_a_turns_input_is_named_by_its_turn():
    """So turn 4's pod can never mount turn 3's input, and the operator finds it again from
    the conversation and the turn alone."""
    assert jobs.input_name("ws-issue-7", 3) != jobs.input_name("ws-issue-7", 4)


def test_an_input_in_any_script_travels_as_ascii():
    """A Secret's data is base64 on the wire: a thread in another script, near the mebibyte
    an input may hold, would otherwise be escaped to several times that, past what the API
    server takes in one request."""
    document = '{"text": "' + "中文 \U0001F600" * 1000 + '"}'
    secret = jobs.build_input("conv-t1-input", "ns", document)
    assert secret["data"][jobs.INPUT_KEY].isascii()
    assert jobs.read_input(secret["data"]) == document
    assert jobs.read_input({}) is None


@pytest.mark.parametrize("data", [None, {}, {"another-key": "eA=="}],
                         ids=["no-data", "empty", "another-key"])
def test_a_secret_that_holds_no_input_reads_as_none(data):
    """None, not an error: an input that is not there is read as gone (decide.given)."""
    assert jobs.read_input(data) is None


@pytest.mark.parametrize("value", ["!!! not base64", base64.b64encode(b"\xff\xfe").decode()],
                         ids=["not-base64", "not-utf8"])
def test_an_input_that_is_not_text_is_a_value_error(value):
    """The one error the operator reads as an input it cannot use (decide.given). Any other
    would crash every wake that reads the input, for good."""
    with pytest.raises(ValueError):
        jobs.read_input({jobs.INPUT_KEY: value})
