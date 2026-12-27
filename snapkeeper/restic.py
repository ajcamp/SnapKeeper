"""Runs restic.exe and turns its output into Python data and exceptions."""
import json
import os
import subprocess
import threading
from pathlib import Path

DEFAULT_EXE = Path(__file__).resolve().parent.parent / "bin" / "restic.exe"

# restic's documented exit codes
INCOMPLETE, NO_REPOSITORY, LOCKED = 3, 10, 11


class ResticError(Exception):
    def __init__(self, code, message):
        super().__init__(message or f"restic failed with exit code {code}")
        self.code = code


class Stopped(Exception):
    """The run was stopped on purpose; .reason is what stop_check returned."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


class Result:
    def __init__(self, code, errors):
        self.code = code
        self.errors = errors    # [(item, message)]


class Restic:
    def __init__(self, repo, exe=DEFAULT_EXE):
        self.repo = str(repo)
        self.exe = str(exe)

    def run(self, *args, on_message=None, on_line=None, stop_check=None, ok=(0,)):
        """Run a restic command.

        on_message is called with each JSON value restic prints; on_line, if
        given, gets standard output as plain lines instead. stop_check is
        polled twice a second; if it returns something truthy, restic is
        killed and Stopped is raised. Exit codes not in ok raise ResticError.
        """
        env = {k: v for k, v in os.environ.items()
               if not k.upper().startswith("RESTIC_")}
        proc = subprocess.Popen(
            [self.exe, "--insecure-no-password", "--no-cache", "--json",
             "-r", self.repo, *map(str, args)],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, env=env,
            encoding="utf-8", errors="replace",
            # Below normal priority, so a backup doesn't slow the PC down.
            creationflags=subprocess.CREATE_NO_WINDOW
            | subprocess.BELOW_NORMAL_PRIORITY_CLASS)

        errors, fatal = [], []
        callback_error = []

        def handle(line):
            line = line.strip()
            if not line:
                return
            try:
                msg = json.loads(line)
            except ValueError:
                errors.append(("", line))
                return
            kind = msg.get("message_type") if isinstance(msg, dict) else None
            if kind == "exit_error":
                fatal.append(msg.get("message", ""))
            elif kind == "error":
                detail = msg.get("error")
                if isinstance(detail, dict):
                    detail = detail.get("message") or str(detail)
                errors.append((msg.get("item", ""), str(detail or msg.get("message", ""))))
            elif on_message:
                on_message(msg)

        def pump(stream, handle):
            for line in stream:
                if callback_error:
                    continue    # keep draining so restic can't block
                try:
                    handle(line)
                except Exception as exc:
                    callback_error.append(exc)

        threads = [threading.Thread(target=pump, args=a, daemon=True)
                   for a in ((proc.stdout, on_line or handle), (proc.stderr, handle))]
        for t in threads:
            t.start()
        reason = None
        try:
            while True:
                try:
                    proc.wait(0.5)
                    break
                except subprocess.TimeoutExpired:
                    reason = stop_check() if stop_check else None
                    if reason or callback_error:
                        break
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            for t in threads:
                t.join()
            proc.stdout.close()
            proc.stderr.close()
        if callback_error:
            raise callback_error[0]
        if reason:
            raise Stopped(reason)
        if proc.returncode not in ok:
            text = fatal + [f"{i}: {m}" if i else m for i, m in errors[:5]]
            raise ResticError(proc.returncode, "\n".join(text))
        return Result(proc.returncode, errors)

    def collect(self, *args, **kw):
        """Run and return the list of JSON values printed."""
        out = []
        self.run(*args, on_message=out.append, **kw)
        return out

    def init(self):
        """Create the repository and return its id."""
        return self.collect("init")[-1]["id"]

    def repo_id(self):
        """The id of the repository that is there now."""
        lines = []      # this one command prints JSON over several lines
        self.run("cat", "config", "--no-lock", on_line=lines.append)
        return json.loads("".join(lines))["id"]

    def snapshots(self):
        return (self.collect("snapshots") or [[]])[-1] or []

    def unlock_stale(self):
        """Clear locks left by a killed restic. Leaves live locks alone."""
        self.run("unlock")

    def files(self, snapshot_id, on_file):
        """Call on_file(restic_path, size, mtime) for each file."""
        def msg(m):
            if m.get("message_type") == "node" and m.get("type") == "file":
                on_file(m["path"], m.get("size", 0), m.get("mtime", ""))
        self.run("ls", snapshot_id, on_message=msg)
