"""Text a person reads, through gettext.

End-user text -- the comments the operator posts on the tracker, the status messages a person
reads with kubectl -- is written as ``_("...")``, Python's own localisation, so it can be
translated without a code change. English is the source language and no translation ships yet
(#18): with none installed, gettext hands back the English unchanged. Logs are for whoever runs
the operator; they stay English and do not go through here.

A translation would be ``agentic_operator/locale/<language>/LC_MESSAGES/agentic_operator.mo``,
picked by the process's locale (LANGUAGE, LC_ALL, LC_MESSAGES, LANG).
"""

from __future__ import annotations

import gettext
from pathlib import Path

DOMAIN = "agentic_operator"
LOCALE_DIR = Path(__file__).resolve().parent.parent / "locale"

_ = gettext.translation(DOMAIN, localedir=LOCALE_DIR, fallback=True).gettext
