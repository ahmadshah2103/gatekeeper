"""Validate the Cursor manifests against Cursor's published JSON schemas.

Usage: uv run --project server python scripts/validate_cursor.py
"""

import json
import sys
from pathlib import Path

from jsonschema import Draft7Validator, Draft202012Validator

ROOT = Path(__file__).resolve().parent.parent
SCHEMAS = Path(__file__).resolve().parent / "cursor-schemas"


def check(doc_path: Path, schema_name: str) -> list[str]:
    schema = json.loads((SCHEMAS / schema_name).read_text())
    validator_cls = Draft202012Validator if "2020-12" in schema.get("$schema", "") else Draft7Validator
    doc = json.loads(doc_path.read_text())
    return [f"{doc_path.relative_to(ROOT)}: {'/'.join(map(str, e.path)) or '/'}: {e.message}" for e in validator_cls(schema).iter_errors(doc)]


def main() -> int:
    errors = check(ROOT / ".cursor-plugin/marketplace.json", "marketplace.schema.json")
    marketplace = json.loads((ROOT / ".cursor-plugin/marketplace.json").read_text())
    for entry in marketplace["plugins"]:
        plugin_dir = (ROOT / entry["source"]).resolve()
        errors += check(plugin_dir / ".cursor-plugin/plugin.json", "plugin.schema.json")
        plugin = json.loads((plugin_dir / ".cursor-plugin/plugin.json").read_text())
        for key in ("skills", "mcpServers", "agents", "commands", "hooks"):
            value = plugin.get(key)
            if isinstance(value, str) and not (plugin_dir / value).exists():
                errors.append(f"{entry['name']}: {key} points at missing {value}")
    for line in errors:
        print(f"ERROR: {line}")
    print("Cursor manifests valid" if not errors else f"{len(errors)} error(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
