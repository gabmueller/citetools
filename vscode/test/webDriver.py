"""Headless driver for the VS Code web workbench served by the VS Code server (used by test/runTest.ts when no
GUI session is available, e.g. a background/SSH session on macOS where Electron cannot start).

Opens the workbench URL in headless Chromium, forwards the extension test output (window.codeAutomationLog) and
exits with the test exit code the workbench reports through window.codeAutomationExit (needs the server to run
with --enable-smoke-test-driver, otherwise the extensionDevelopmentPath/extensionTestsPath payload is ignored).

Screenshots: a test logs `CITEDITOR_SCREENSHOT {"path": "/abs/file.png", "selector": "<css, optional>"}`; the driver
saves a PNG of the workbench (or of that element) to the path (test/suite/screenshots uses this).

    uv run --no-project --python 3.12 --with playwright==1.65.3 python -I test/webDriver.py <url> <timeout-s> <log>
"""
import json
import os
import re
import sys
import threading

from playwright.sync_api import sync_playwright

# workbench chatter that is not test output (still written to the full log file)
NOISE = re.compile(r"^(\[(AgentHost|ChatModelSelection|RemoteAgentHost|CopilotCli|AccountPolicyGate|reconnection-grace)"
                   r"|Resolving connection token|Resolved connection token|Creating a socket|Via 'product\.json"
                   r"|Updating additional builtin|Settings Sync:)")


def fmt(args):
    """console.log-style %s/%d/%o substitution (mocha's spec reporter logs format strings)."""
    if not args:
        return ""
    head, rest = str(args[0]), list(args[1:])

    def sub(m):
        if m.group(0) == "%%":
            return "%"
        return str(rest.pop(0)) if rest else m.group(0)

    if isinstance(args[0], str):
        head = re.sub(r"%[sdifoOjc%]", sub, head)
    return " ".join([head, *map(str, rest)])


def main():
    url = sys.argv[1]
    timeout = float(sys.argv[2]) if len(sys.argv) > 2 else 900
    log = open(sys.argv[3], "w") if len(sys.argv) > 3 else None
    done = threading.Event()
    result = {"code": 1}
    shots = []

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1600, "height": 1000}, device_scale_factor=2)

        def on_exit(code, *_logs):
            result["code"] = int(code)
            done.set()

        def on_log(kind, args):
            try:
                text = fmt(args)
            except Exception:  # noqa: BLE001
                text = str(args)
            if log:
                log.write(f"[{kind}] {text}\n")
                log.flush()
            if text.startswith("CITEDITOR_SCREENSHOT "):
                try:
                    shots.append(json.loads(text.split(" ", 1)[1]))
                except ValueError:
                    pass
                return
            if not NOISE.match(text):
                (sys.stderr if kind == "error" else sys.stdout).write(text + "\n")
                sys.stdout.flush()

        page.expose_function("codeAutomationExit", on_exit)
        page.expose_function("codeAutomationLog", on_log)
        page.on("pageerror", lambda e: log and log.write(f"[page error] {e}\n"))
        page.goto(url)
        waited = 0.0
        while not done.is_set() and waited < timeout:
            page.wait_for_timeout(250)
            waited += 0.25
            while shots:  # taken here, not inside the exposed callback (sync API re-entrancy)
                req = shots.pop(0)
                try:
                    tmp = req["path"] + ".part.png"
                    if req.get("selector"):
                        page.locator(req["selector"]).first.screenshot(path=tmp)
                    else:
                        page.screenshot(path=tmp)
                    os.replace(tmp, req["path"])
                except Exception as e:  # noqa: BLE001
                    sys.stderr.write(f"webDriver: screenshot {req} failed: {e}\n")
        if not done.is_set():
            sys.stderr.write(f"webDriver: no test result after {timeout} s\n")
            result["code"] = 3
        browser.close()
    sys.exit(result["code"])


if __name__ == "__main__":
    main()
