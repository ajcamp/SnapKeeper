"""Talks to the optional admin helper (see helper/backup-helper.ps1), which
backs up through a shadow copy so that open files can be read."""
import ctypes
import json
import os
import subprocess
import time
import uuid
from pathlib import Path

from .restic import Output, Result, ResticError, Stopped

APP = Path(__file__).resolve().parent.parent
NAME = "SnapKeeper Helper"
HOME = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / NAME
REQUESTS = APP / "data" / "helper"
QUIET = subprocess.CREATE_NO_WINDOW


class Unavailable(Exception):
    """The helper couldn't take the job; back up without it."""


class HelperError(Exception):
    pass


def _alive(pid):
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = ctypes.c_void_p
    handle = k32.OpenProcess(0x100000, False, pid)      # SYNCHRONIZE
    if not handle:
        return ctypes.get_last_error() == 5     # exists, but isn't ours to open
    gone = k32.WaitForSingleObject(ctypes.c_void_p(handle), 0) == 0
    k32.CloseHandle(ctypes.c_void_p(handle))
    return not gone


def _whoami():
    """(account name, security id) of the current user"""
    text = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True,
                          text=True, creationflags=QUIET).stdout.strip()
    return tuple(text.strip('"').split('","'))


def keep_access(repo):
    """The helper runs as another account, and what it writes gets the folder's
    inherited permissions. Make sure those include this user, or we couldn't
    read our own backups. The user owns the folder, so needs no admin rights."""
    fs = ctypes.create_unicode_buffer(32)
    ctypes.windll.kernel32.GetVolumeInformationW(
        Path(repo).anchor, None, 0, None, None, None, fs, 32)
    if fs.value.upper() not in ("NTFS", "REFS"):
        return                          # FAT and exFAT have no permissions
    name, sid = _whoami()
    shown = subprocess.run(["icacls", str(repo)], capture_output=True, text=True,
                           creationflags=QUIET).stdout.lower()
    if f"{name.lower()}:(oi)(ci)(f)" in shown or f"{name.lower()}:(i)(oi)(ci)(f)" in shown:
        return
    done = subprocess.run(["icacls", str(repo), "/grant", f"*{sid}:(OI)(CI)F", "/q"],
                          capture_output=True, text=True, creationflags=QUIET)
    if done.returncode:
        raise Unavailable("Couldn't set permissions on the backup folder")


class Helper:
    def __init__(self, home=HOME, requests=REQUESTS, start=None):
        self.home, self.requests = Path(home), Path(requests)
        self.out = self.home / "out"
        self._start = start or self._start_task

    def installed(self):
        """True if this version of the helper is in place."""
        try:
            return ((self.home / "backup-helper.ps1").read_bytes()
                    == (APP / "helper" / "backup-helper.ps1").read_bytes())
        except OSError:
            return False

    @staticmethod
    def _start_task():
        done = subprocess.run(["schtasks", "/run", "/tn", NAME], capture_output=True,
                              text=True, creationflags=QUIET)
        if done.returncode:
            raise Unavailable(done.stderr.strip() or "The helper task didn't start")

    def _read(self, name):
        try:
            return (self.out / name).read_text("utf-8")
        except OSError:
            return ""

    def _done(self, job):
        try:
            answer = json.loads(self._read("done.json"))
        except ValueError:
            return None
        return answer if answer.get("id") == job else None

    def backup(self, repo, host, sources, patterns, on_message=None, stop_check=None,
               ok=(0,), patience=30):
        """Like Restic.run("backup", ...). Raises Unavailable if it never started."""
        keep_access(repo)
        job = uuid.uuid4().hex
        self.requests.mkdir(parents=True, exist_ok=True)
        stop = self.requests / "stop"
        stop.unlink(missing_ok=True)
        (self.requests / "request.json").write_text(json.dumps({
            "id": job, "pid": os.getpid(), "host": host, "repo": str(repo),
            "sources": list(map(str, sources)), "patterns": patterns}), "utf-8")
        self._start()
        deadline = time.monotonic() + patience
        while not self._read("started.txt").startswith(job + " "):
            answer = self._done(job)
            if answer:
                raise Unavailable(answer["message"] or "The helper couldn't start restic")
            if time.monotonic() > deadline:
                stop.touch()            # in case it starts late
                raise Unavailable("The helper didn't answer")
            time.sleep(0.1)
        pid = int(self._read("started.txt").split()[1])

        output, reason, answer = Output(on_message), None, None
        with open(self.out / "stdout.txt", "rb") as a, open(self.out / "stderr.txt", "rb") as b:
            rest = {a: b"", b: b""}

            def read():
                for stream in rest:
                    *lines, rest[stream] = (rest[stream] + stream.read()).split(b"\n")
                    for line in lines:
                        output.handle(line.decode("utf-8", "replace"))
            try:
                while True:
                    answer = self._done(job)
                    read()
                    if answer:
                        break
                    if not _alive(pid):
                        answer = self._done(job)
                        break
                    if not reason and stop_check:
                        reason = stop_check()
                        if reason:
                            stop.touch()
                    time.sleep(0.4)
            except BaseException:
                stop.touch()
                raise
            read()
        if reason:
            raise Stopped(reason)
        if not answer:
            raise ResticError(-1, "The backup helper stopped unexpectedly")
        if answer["message"]:
            raise ResticError(answer["code"], answer["message"])
        return output.result(answer["code"], ok)

    def install(self, remove=False):
        """Put the helper in place, or take it away. Windows asks for approval."""
        self.requests.mkdir(parents=True, exist_ok=True)
        log = self.requests / "install.log"
        log.unlink(missing_ok=True)
        sid = _whoami()[1]

        def quoted(text):
            return "'" + str(text).replace("'", "''") + "'"
        args = (f'-NoProfile -ExecutionPolicy Bypass -File "{APP / "helper" / "install.ps1"}" '
                f'-RequestDir "{self.requests}" -UserSid {sid} -Log "{log}"'
                + (" -Remove" if remove else ""))
        done = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "try { Start-Process powershell -Verb RunAs -Wait -WindowStyle Hidden "
             f"-ArgumentList {quoted(args)} -ErrorAction Stop }} catch {{ exit 5 }}"],
            creationflags=QUIET)
        if done.returncode:
            raise HelperError("Windows didn't give approval, so nothing was changed.")
        result = log.read_text("utf-8").strip() if log.exists() else "The installer didn't finish"
        if result != "ok":
            raise HelperError(result)
