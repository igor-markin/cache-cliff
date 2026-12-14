"""Print the CHANGELOG section for a version, or check versions match.

Usage:
  python scripts/dev/release_notes.py 0.1.0          # print notes
  python scripts/dev/release_notes.py --check 0.1.0  # exit 1 on mismatch
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def section(version):
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    m = re.search(r"^## \[?%s\]?[^\n]*\n(.*?)(?=^## |\Z)" % re.escape(version), text, re.S | re.M)
    if not m:
        return None
    lines = [l for l in m.group(1).splitlines() if not re.match(r"^\[[^\]]+\]: ", l)]
    return "\n".join(lines).strip()


def check(version):
    errors = []
    plugin = json.loads((ROOT / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))
    if plugin.get("version") != version:
        errors.append("plugin.json version %r != tag %r" % (plugin.get("version"), version))
    if not section(version):
        errors.append("CHANGELOG.md has no section for %s" % version)
    for e in errors:
        print("error: " + e, file=sys.stderr)
    return 1 if errors else 0


def main(argv):
    if len(argv) == 2 and argv[0] == "--check":
        return check(argv[1])
    if len(argv) == 1:
        notes = section(argv[0])
        if not notes:
            print("error: no CHANGELOG section for %s" % argv[0], file=sys.stderr)
            return 1
        print(notes)
        print("\n**Install:** `/plugin install cache-cliff --marketplace igor-markin/cache-cliff`")
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
