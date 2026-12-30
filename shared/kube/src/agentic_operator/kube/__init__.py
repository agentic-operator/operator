"""Kubernetes client helpers for our custom resources and for launching Jobs/PVCs.

Call :func:`load_config` once at process start (in-cluster when running as a pod, otherwise
the local kubeconfig). The API accessors are cached singletons.
"""

from __future__ import annotations

import base64
import json
from functools import lru_cache
from typing import Any

from kubernetes import client, config
from kubernetes.client.exceptions import ApiException

GROUP = "agentic-operator.github.io"
VERSION = "v1alpha1"

# CRD plural names.
WORKSPACES = "agentworkspaces"
ROLES = "agentroles"
CONVERSATIONS = "agentconversations"
SKILLS = "agentskills"
# Cluster-scoped: an admin offers a runtime to every namespace (README.md#runtimes).
RUNTIMES = "agentruntimes"


def load_config() -> None:
    """Load in-cluster config when available, else the local kubeconfig."""
    try:
        config.load_incluster_config()
    except config.ConfigException:
        config.load_kube_config()


@lru_cache(maxsize=1)
def custom_objects() -> client.CustomObjectsApi:
    return client.CustomObjectsApi()


@lru_cache(maxsize=1)
def batch() -> client.BatchV1Api:
    return client.BatchV1Api()


@lru_cache(maxsize=1)
def core() -> client.CoreV1Api:
    return client.CoreV1Api()


@lru_cache(maxsize=1)
def authentication() -> client.AuthenticationV1Api:
    return client.AuthenticationV1Api()


def review_token(token: str, audience: str) -> Any:
    """The API server's review of a ServiceAccount token, for one audience: who it was issued
    to, and the pod it is bound to. A token issued for another audience is not authenticated."""
    body = client.V1TokenReview(spec=client.V1TokenReviewSpec(token=token, audiences=[audience]))
    return authentication().create_token_review(body).status


def crd(name: str) -> dict[str, Any]:
    """An installed CustomResourceDefinition, as the API serves it (camelCase, not the client's
    snake_case models)."""
    response = client.ApiextensionsV1Api().read_custom_resource_definition(
        name, _preload_content=False)
    found: dict[str, Any] = json.loads(response.data)
    return found


def get_cr(plural: str, namespace: str, name: str) -> dict[str, Any]:
    obj: dict[str, Any] = custom_objects().get_namespaced_custom_object(
        GROUP, VERSION, namespace, plural, name
    )
    return obj


def get_cluster_cr(plural: str, name: str) -> dict[str, Any]:
    """A cluster-scoped custom resource of ours, by name; ``ApiException`` 404 when absent."""
    obj: dict[str, Any] = custom_objects().get_cluster_custom_object(GROUP, VERSION, plural, name)
    return obj


def cluster_cr_exists(plural: str, name: str) -> bool:
    try:
        get_cluster_cr(plural, name)
        return True
    except ApiException as exc:
        if exc.status == 404:
            return False
        raise


def list_cr(plural: str, namespace: str) -> list[dict[str, Any]]:
    """Every CR of this kind in the namespace. Used for the role catalogue triage staffs from."""
    resp: dict[str, Any] = custom_objects().list_namespaced_custom_object(
        GROUP, VERSION, namespace, plural
    )
    items: list[dict[str, Any]] = resp.get("items", [])
    return items


def create_cr(plural: str, namespace: str, body: dict[str, Any]) -> dict[str, Any]:
    obj: dict[str, Any] = custom_objects().create_namespaced_custom_object(
        GROUP, VERSION, namespace, plural, body
    )
    return obj


def patch_cr_status(
    plural: str,
    namespace: str,
    name: str,
    status: dict[str, Any],
    resource_version: str | None = None,
) -> dict[str, Any]:
    """Merge-patch the status subresource.

    Only the keys present in ``status`` are touched, so a concurrent writer's other fields
    survive. Pass ``resource_version`` to make the patch conditional: the API server rejects
    it with 409 if the object changed since it was read, which turns a silent lost update
    into a retryable conflict.
    """
    body: dict[str, Any] = {"status": status}
    if resource_version is not None:
        body["metadata"] = {"resourceVersion": resource_version}
    obj: dict[str, Any] = custom_objects().patch_namespaced_custom_object_status(
        GROUP, VERSION, namespace, plural, name, body
    )
    return obj


def patch_cr(plural: str, namespace: str, name: str, body: dict[str, Any]) -> dict[str, Any]:
    obj: dict[str, Any] = custom_objects().patch_namespaced_custom_object(
        GROUP, VERSION, namespace, plural, name, body
    )
    return obj


class SecretAccessDenied(Exception):
    """The API server refused the read. Says nothing about whether the Secret exists."""


def delete_cr(plural: str, namespace: str, name: str) -> None:
    """Delete a CR. Dependents with an ownerReference to it are garbage-collected."""
    custom_objects().delete_namespaced_custom_object(GROUP, VERSION, namespace, plural, name)


def secret_has_key(namespace: str, name: str, key: str) -> bool:
    """Whether a Secret exists AND carries this key, with something under it.

    A 403 raises rather than returning False: "I was not allowed to look" is a different
    finding from "it is not there", and conflating them tells an operator to create Secrets
    that already exist. Any other API error is treated as absent, which is the safe reading.
    """
    try:
        secret = core().read_namespaced_secret(name, namespace)
    except ApiException as exc:
        if exc.status in (401, 403):
            raise SecretAccessDenied(f"{exc.status} reading secret {namespace}/{name}") from exc
        return False
    return bool((secret.data or {}).get(key))


def cr_exists(plural: str, namespace: str, name: str) -> bool:
    try:
        get_cr(plural, namespace, name)
        return True
    except ApiException as exc:
        if exc.status == 404:
            return False
        raise


def secret_value(namespace: str, name: str, key: str) -> str:
    """Read and base64-decode a key from a namespaced Secret."""
    secret = core().read_namespaced_secret(name, namespace)
    data = secret.data or {}
    if key not in data:
        raise KeyError(f"key {key!r} not in secret {namespace}/{name}")
    return base64.b64decode(data[key]).decode("utf-8")
