"""Test the release archive, including a public Host call on macOS."""

import argparse
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "Fixtures"


def host_smoke_command(archive):
    directory = os.environ.get("COMPUTER_MCP_TEST_HOST")
    if not directory:
        raise ValueError("Set COMPUTER_MCP_TEST_HOST to the provisioned Host smoke directory")
    helper = Path(directory).resolve() / "verify-package.py"
    if not helper.is_file():
        raise ValueError(f"Provisioned Host smoke helper is missing: {helper}")
    revision = (ROOT / ".github" / "computer-mcp-host.sha").read_text().strip()
    if not re.fullmatch(r"[0-9a-f]{40}", revision) or revision == "0" * 40:
        raise ValueError("The Host pin must be a full lowercase Git SHA")
    return [
        sys.executable, str(helper), "--host-revision", revision, "--archive", str(archive),
        "--case", str(FIXTURES / "package_smoke.json"),
        "--bind", "claude-code", str(FIXTURES / "host_vendor.py"),
        "--bind", "python-runtime", str(Path(sys.executable).resolve()),
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output_directory", type=Path)
    parser.add_argument("--plugin-only", action="store_true",
                        help="run the portable package and plugin tests")
    args = parser.parse_args()
    output = args.output_directory.resolve()
    archive = output / "claude.zip"
    smoke = None
    if sys.platform == "darwin" and not args.plugin_only:
        try:
            smoke = host_smoke_command(archive)
        except (OSError, ValueError) as error:
            parser.error(str(error))

    subprocess.run(
        [sys.executable, "-B", str(ROOT / "scripts/build_package.py"), str(output)],
        check=True, cwd=ROOT,
    )
    environment = dict(os.environ, CLAUDE_TEST_ARCHIVE=str(archive))
    status = subprocess.call(
        [sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests", "-p", "test_*.py"],
        cwd=ROOT, env=environment,
    )
    if status or smoke is None:
        return status
    # Keep stdout reserved for the package receipt consumed by CI.
    return subprocess.call(smoke, cwd=ROOT, stdout=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
