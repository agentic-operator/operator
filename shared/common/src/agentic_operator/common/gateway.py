"""The model gateway, as every component names it (docs/DESIGN.md#the-model-gateway).

agentgateway, standalone, holds the Anthropic key and the hash of each issue's key. A turn's
runner calls it with its issue's key; the operator writes its configuration and reads what each
key has spent from its admin API, which the chart's NetworkPolicy opens to the operator alone.
One definition of each name and number here, for the operator, the runner and the chart's tests:
a port or a path that drifted on one side would fail every turn, or count nothing.
"""

from __future__ import annotations

import hashlib

# The proxy's port, and the admin API's, as the gateway's Service names them: a runner's pod
# reads <SERVICE>_SERVICE_HOST and <SERVICE>_SERVICE_PORT_LLM; the operator asks the admin port.
# The chart binds the admin API there (ADMIN_ADDR) and lets the operator alone reach it.
PORT = 4000
PORT_NAME = "llm"
ADMIN_PORT = 15000
ADMIN_PORT_NAME = "admin"

# Where the gateway's pod holds its configuration (the operator's Secret, mounted whole: a file
# mounted by subPath is never updated), the Anthropic key, and its spend database.
CONFIG_DIR = "/etc/agentgateway"
CONFIG_KEY = "config.yaml"
KEY_FILE = "/var/run/secrets/anthropic/api-key"
DATA_DIR = "/var/lib/agentgateway"

# Each key's one budget: the issue's, in USD, for the issue's whole life.
BUDGET = "issue"

# The model a runner asks for to learn whether the gateway knows its key: it matches the
# gateway's claude-* route and no key may use it, so a known key gets 403 and an unknown one 401,
# both before anything reaches Anthropic.
PROBE_MODEL = "claude-agentic-key-probe"


def key_name(namespace: str, conversation: str) -> str:
    """The name the gateway knows an issue's key by: in its file, in its spend, in its logs."""
    return f"{namespace}/{conversation}"


def key_hash(key: str) -> str:
    """The key as the gateway's file holds it: the SHA-256 of its bytes as sent, in hex."""
    return "sha256:" + hashlib.sha256(key.encode()).hexdigest()
