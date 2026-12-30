{{- define "agentic-operator.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "agentic-operator.fullname" -}}
{{- if .Values.fullnameOverride -}}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}

{{- define "agentic-operator.labels" -}}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{ include "agentic-operator.selectorLabels" . }}
{{- if .Chart.AppVersion }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end -}}

{{- define "agentic-operator.selectorLabels" -}}
app.kubernetes.io/name: {{ include "agentic-operator.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{- define "agentic-operator.imageTag" -}}
{{- default .Chart.AppVersion .Values.image.tag -}}
{{- end -}}

{{- define "agentic-operator.operatorImage" -}}
{{- printf "%s/%s:%s" .Values.image.registry .Values.image.operator (include "agentic-operator.imageTag" .) -}}
{{- end -}}

{{- define "agentic-operator.receiverImage" -}}
{{- printf "%s/%s:%s" .Values.image.registry .Values.image.receiver (include "agentic-operator.imageTag" .) -}}
{{- end -}}

{{- /*
image.broker is new in v0.28.0-dev: an upgrade that kept an older chart's values (--reuse-values)
has none, and fails here rather than install an image name no registry holds.
*/ -}}
{{- define "agentic-operator.brokerImage" -}}
{{- $name := required "image.broker is unset: since v0.28.0-dev each app has its own image; upgrade without --reuse-values (docs/UPGRADING.md)" .Values.image.broker -}}
{{- printf "%s/%s:%s" .Values.image.registry $name (include "agentic-operator.imageTag" .) -}}
{{- end -}}

{{- /*
The model gateway's image: agentgateway, straight from its maker, by digest. Not a value: the
operator writes this build's configuration and reads its admin API, and its pod holds the
Anthropic key (docs/DESIGN.md#the-model-gateway). It is public, so that pod, which runs as the
namespace's default ServiceAccount, needs no pull secret. The end-to-end suite's k3s pulls the
same one (e2e/stack.sh, held equal by tests/test_chart_gateway.py).
*/ -}}
{{- define "agentic-operator.gatewayImage" -}}
cr.agentgateway.dev/agentgateway:v1.8.1@sha256:d6298255637ec9712b02287d7eb097dc419dd2093b0946567714b51838b9b695
{{- end -}}

{{- /*
The broker's Deployment and Service, and the name the operator hands each turn's pod: a pod
finds the broker by the variables Kubernetes sets for this Service (common/jobs.py, broker_env).
*/ -}}
{{- define "agentic-operator.brokerName" -}}
{{- printf "%s-broker" (include "agentic-operator.fullname" .) | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- /*
This release's runner image: what an AgentRuntime's image is built FROM, and what the broker
names when it refuses a runner of another release (README.md#runtimes).
*/ -}}
{{- define "agentic-operator.runnerBaseImage" -}}
{{- printf "%s/%s:%s" .Values.image.registry .Values.image.runner (include "agentic-operator.imageTag" .) -}}
{{- end -}}

{{- /*
The image of the chart's runtime: runner.image, else this release's runner image.
*/ -}}
{{- define "agentic-operator.runnerImage" -}}
{{- default (include "agentic-operator.runnerBaseImage" .) .Values.runner.image -}}
{{- end -}}

{{- /*
The chart's AgentRuntime, which a workspace that names none runs in. One name for both the object
and the operator's DEFAULT_RUNTIME, so the two cannot drift.
*/ -}}
{{- define "agentic-operator.defaultRuntime" -}}
claude-agent
{{- end -}}

{{- /*
The OPA build that runs the decision policy, in the operator's pod and in the check before a
deploy. Not a value: the policy's tests run on this build (docker/dev.Dockerfile and the
operator's test stage, held equal to it by tests/test_chart_policy.py and
tests/test_policy_tooling.py), and it is public, so the check, which runs as the namespace's
default ServiceAccount, needs no pull secret.
*/ -}}
{{- define "agentic-operator.opaImage" -}}
openpolicyagent/opa:1.23.3-static
{{- end -}}

{{- /*
The decision policy's files (README.md#the-decision-flow): the operator's catalog and Rego, and the flow --
policy.flow when set, otherwise the default flow shipped beside them.
*/ -}}
{{- define "agentic-operator.policyData" -}}
catalog.yaml: |-
{{ .Files.Get "files/policy/catalog.yaml" | indent 2 }}
engine.rego: |-
{{ .Files.Get "files/policy/engine.rego" | indent 2 }}
validate.rego: |-
{{ .Files.Get "files/policy/validate.rego" | indent 2 }}
flow.yaml: |-
{{- if .Values.policy.flow }}
{{ toYaml .Values.policy.flow | indent 2 }}
{{- else }}
{{ .Files.Get "files/policy/default-flow.yaml" | indent 2 }}
{{- end }}
{{- end -}}

{{- /*
The model gateway's Deployment and Service, and the Secret the operator writes its
configuration to: a turn's pod finds the gateway by the variables Kubernetes sets for this
Service (common/jobs.py, gateway_env).
*/ -}}
{{- define "agentic-operator.gatewayName" -}}
{{- printf "%s-gateway" (include "agentic-operator.fullname" .) | trunc 63 | trimSuffix "-" -}}
{{- end -}}
