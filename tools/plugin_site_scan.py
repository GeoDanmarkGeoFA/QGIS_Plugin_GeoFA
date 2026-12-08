"""Runs the security checks of plugins.qgis.org, Bandit and detect-secrets, on the release files
(as tools/build_zip.py packs them). Plain Python is enough:

    pip install bandit detect-secrets
    python tools/plugin_site_scan.py

plugins.qgis.org scans every uploaded version and blocks it on critical findings (e.g. Bandit's
hard-coded passwords, which it finds by variable names such as *password*); the rest are shown
as warnings on the plugin's page. This check fails on any finding of either tool, so the
version comes through clean. A finding that is safe gets "# nosec <test id>" and a comment why.
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_zip import FOLDER, install, release_files  # noqa: E402


def run(folder, *command):
    return subprocess.run([sys.executable, "-m", *command], cwd=folder, capture_output=True, text=True)


def main():
    with tempfile.TemporaryDirectory(prefix="geofa_scan_") as folder:
        install(folder, release_files())
        bandit = run(folder, "bandit", "-r", FOLDER, "-q", "-f", "custom",
                     "--msg-template", "{relpath}:{line} {test_id} {severity} {msg}")
        if bandit.returncode not in (0, 1):
            print(bandit.stdout, bandit.stderr, sep="\n")
            return 2
        found = bandit.stdout.split("\n")
        secrets = run(folder, "detect_secrets", "scan", "--all-files", FOLDER)
        if secrets.returncode:
            print(secrets.stderr)
            return 2
        found += [f"{path}:{secret['line_number']} {secret['type']}"
                  for path, items in json.loads(secrets.stdout)["results"].items() for secret in items]
    found = [line for line in found if line.strip()]
    print("Bandit and detect-secrets:", *found or ["nothing found"], sep="\n  ")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
