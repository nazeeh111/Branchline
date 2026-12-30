#!/usr/bin/env python3
"""Run the existing project study or its corruption tests on the wide inputs."""

import json
import runpy
import sys
from pathlib import Path


def main():
    here = Path(__file__).resolve().parent
    projects = here.parent / "projects"
    sys.path.insert(0, str(projects))
    import inputs

    # Select the fixed input catalogue before importing any study or checker.
    inputs.HERE = here
    inputs.CASES = json.loads((here / "cases.json").read_text())
    inputs.PACKAGES = json.loads((here / "packages.json").read_text())
    controls = sys.argv[1:2] == ["--controls"]
    if controls:
        del sys.argv[1]
    runpy.run_path(
        str(projects / ("test_controls.py" if controls else "study.py")), run_name="__main__"
    )


if __name__ == "__main__":
    main()
