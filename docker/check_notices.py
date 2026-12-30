"""Check 4's part inside the image (docker/check-image.sh): THIRD_PARTY_NOTICES is true of it.

Prints what is not, one line each:

- a path the notices name for this image, and the image does not have;
- an archive of packages, whose licenses nothing below sees, that the notices do not name;
- a Python package under a license that asks for more than its own text -- its source, a notice --
  or under one it does not say, that the notices do not name;
- Claude Code changed: it may be passed on only as Anthropic publishes it.

Run by the image's own Python, whose packages it reads: the standard library alone.
"""

import glob
import hashlib
import importlib.metadata
import re
import sys
from base64 import urlsafe_b64encode
from pathlib import Path

PERMISSIVE = r"\b(MIT|0?BSD|Apache|ISC|PSF|Python Software Foundation|Unlicense|Zlib)\b"
ASKS_MORE = r"GPL|MPL|EPL|CDDL|EUPL|OSL|SSPL|BUSL"

app = sys.argv[1]
notices = Path("/licenses/THIRD_PARTY_NOTICES")
text = notices.read_text() if notices.is_file() else ""  # missing: the files' own check says so

_, *sections = re.split(r"^In (.+):$", text, flags=re.M)
named_paths = []
for heading, section in zip(sections[::2], sections[1::2], strict=True):
    if heading == "every image" or app in re.split(r", | and ", heading):
        named_paths += re.findall(r"^ +(/\S+)$", section, re.M)
for path in named_paths:
    if not glob.glob(path):
        print(f"notices: name {path}, which is not in the image")
for top in Path("/").iterdir():
    if top.is_symlink() or top.name in ("proc", "sys"):
        continue
    for archive in top.rglob("*.whl"):
        if not any(archive.match(path) for path in named_paths):
            print(f"notices: do not name {archive}, an archive of packages")

prose = re.sub(r"(https:/)?/\S+", "", text)  # a path or a link names no package
for dist in importlib.metadata.distributions():
    meta = dist.metadata
    said = " ".join([meta.get("License-Expression") or "",
                     (meta.get("License") or "").partition("\n")[0],
                     *(c for c in meta.get_all("Classifier") or [] if c.startswith("License"))])
    named = re.search(rf"(?<![\w-]){re.escape(meta['Name'])}(?![\w-])", prose)
    if not named and (re.search(ASKS_MORE, said) or not re.search(PERMISSIVE, said)):
        print(f"notices: do not name {meta['Name']}, whose license is {said.strip() or 'not said'}")
    for file in dist.files or []:
        if file.match("claude_agent_sdk/_bundled/claude") and file.hash:
            with open(str(file.locate()), "rb") as program:
                digest = hashlib.file_digest(program, file.hash.mode).digest()
            if urlsafe_b64encode(digest).decode().rstrip("=") != file.hash.value:
                print("notices: Claude Code is not as Anthropic publishes it")
