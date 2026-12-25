"""Stops personal details from getting into the repository: serial numbers, home addresses, MAC addresses, local paths.

Run: python tools/check_private.py [--history]    (exit code 1 when something is found)
"""
import re
import subprocess
import sys

RULES = {
    "dongle serial": r"\b[A-Z]{2}\d{8}\b",
    "inverter serial": r"\b\d{5}[A-Z]\d{4}\b",
    "MAC address": r"\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b",
    "home address": r"\b(?:192\.168|10\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}\b",
    "Tailscale name": r"\b[\w-]+\.[\w-]+\.ts\.net\b",
    "local path": r"[A-Za-z]:\\{1,2}(?:Users|Claude|Codex)\b|/home/\w+",
}
ALLOWED = {"XX00000000", "192.168.1.50", "pc.example.ts.net", "10.10.10.1",     # examples, and every dongle's own hotspot
           "10.0.2.2", "172.16.0.1", "172.31.255.254"}                          # the emulator's host, edges of a range
NEVER = re.compile(r"(^|/)(secrets|data)/|\.(db|token|log|apk|pdf)$|(^|/)config\.json$")


def git(*a) -> str:
    return subprocess.run(["git", *a], check=True, capture_output=True).stdout.decode("utf-8", "replace")


def main() -> int:
    history = "--history" in sys.argv
    names = git("log", "--all", "--name-only", "--format=") if history else git("ls-files")
    found = [f"file not allowed: {n}" for n in sorted(set(names.split("\n"))) if n and NEVER.search(n)]
    if history:
        lines = (("history", x[1:]) for x in git("log", "--all", "-p", "--format=").split("\n") if x.startswith("+"))
    else:
        lines = (x.split(":", 1) for x in git("grep", "-I", "--no-color", "-e", "").split("\n") if ":" in x)
    for where, text in lines:
        for rule, rx in RULES.items():
            found += [f"{where}: {rule}" for m in re.findall(rx, text) if m not in ALLOWED]
    for x in sorted(set(found)):
        print(x)                       # the value itself is not printed: CI logs may be public
    print("nothing private found" if not found else f"{len(found)} findings")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
