"""Build the release archive, then run the ordinary plugin suite against it."""

import argparse
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output_directory", type=Path)
    args = parser.parse_args()
    output = args.output_directory.resolve()
    subprocess.run(
        [sys.executable, "-B", str(ROOT / "scripts/build_package.py"), str(output)],
        check=True, cwd=ROOT,
    )
    environment = dict(os.environ, CLAUDE_TEST_ARCHIVE=str(output / "claude.zip"))
    return subprocess.call(
        [sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests", "-p", "test_*.py"],
        cwd=ROOT, env=environment,
    )


if __name__ == "__main__":
    sys.exit(main())
