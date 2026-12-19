"""Run offline regression checks in separate processes, without deployment settings."""
import argparse
import os
from pathlib import Path
import subprocess
import sys

BACKEND = ("import", "snapshot", "identity", "server", "switch", "wechat",
           "digest", "cleanup", "logs", "security")
BROWSER = ("models_ui", "links", "clawbot")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=["all", "backend", "browser"], default="all")
    suite = parser.parse_args().suite
    names = {"backend": BACKEND, "browser": BROWSER, "all": BACKEND + BROWSER}[suite]
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("PM_")}
    env.update(PYTHONUTF8="1", NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
    root = Path(__file__).resolve().parent
    for name in names:
        print(f"\n--- check_{name} ---", flush=True)
        subprocess.run([sys.executable, "-B", str(root / f"check_{name}.py")],
                       cwd=root.parent, env=env, check=True)
    print(f"Passed {len(names)} suites.")


if __name__ == "__main__":
    main()
