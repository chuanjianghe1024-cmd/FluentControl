"""Run inside the Gateway via stdin. Export its read credential to a dedicated volume."""
import os
from pathlib import Path
import re
import tempfile


def prepare(source, directory):
    for path, is_dir in ((source, False), (directory, True)):
        info = path.lstat()
        if (path.is_symlink() or not (path.is_dir() if is_dir else path.is_file())
                or info.st_uid != os.getuid() or info.st_mode & 0o077):
            raise SystemExit("Expected a private Gateway-owned reader file and directory.")
    token = source.read_bytes().strip()
    if not re.fullmatch(rb"[0-9A-Fa-f]{64}", token):
        raise SystemExit("Invalid Gateway reader token.")
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as output:
        try:
            output.write(token)
            output.flush()
            os.fsync(output.fileno())
            os.replace(output.name, directory / "gateway.token")
        finally:
            Path(output.name).unlink(missing_ok=True)


if __name__ == "__main__":
    prepare(Path("/data/gateway.token"), Path("/reader"))
