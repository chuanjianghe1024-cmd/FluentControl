"""Build or check a trusted source package without running its code. Python 3.10+."""
import argparse
import ast
import json
from pathlib import Path
import re


def package(path):
    manifest = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or set(manifest) != {"id", "version", "runtime", "permissions"}:
        raise ValueError("Expected exactly id, version, runtime and permissions")
    identity = manifest["id"]
    if not isinstance(identity, str) or not re.fullmatch(r"[a-z0-9_-]{1,48}", identity):
        raise ValueError("Invalid plugin id")
    if not isinstance(manifest["version"], str) or not 1 <= len(manifest["version"]) <= 24:
        raise ValueError("Invalid version")
    if manifest["runtime"] != "micropython-v1":
        raise ValueError("Unsupported runtime")
    permissions = manifest["permissions"]
    if not isinstance(permissions, list) or any(p not in ("network.wol", "events.emit") for p in permissions):
        raise ValueError("Unsupported permissions")
    source = (path / "plugin.py").read_text(encoding="utf-8")
    if not 1 <= len(source.encode()) <= 8192:
        raise ValueError("Source must be between 1 and 8192 bytes")
    module = ast.parse(source)
    if not any(isinstance(node, ast.FunctionDef) and node.name == "run" for node in module.body):
        raise ValueError("Define a top-level def run(ctx, arguments)")
    compile(module, str(path / "plugin.py"), "exec")
    raw = json.dumps({**manifest, "source": source}, ensure_ascii=True, separators=(",", ":")).encode()
    if len(raw) > 12288:
        raise ValueError("Package exceeds 12 KiB")
    return path / (identity + ".fcsplugin.json"), raw


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--check", action="store_true", help="Compare with the packaged file without writing")
    args = parser.parse_args()
    try:
        output, data = package(args.directory)
        if args.check:
            existing = output.read_bytes()
            if len(existing) > 12288 or json.loads(existing) != json.loads(data):
                raise ValueError("Package differs from source or exceeds 12 KiB. Rebuild it first.")
            print("PASS:", output.name, "matches the source")
        else:
            output.write_bytes(data)
            print("Created", output, "bytes:", len(data))
    except (OSError, ValueError, SyntaxError) as exc:
        parser.error(str(exc))
