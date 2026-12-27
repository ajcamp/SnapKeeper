# SnapKeeper

A Windows backup program: [restic](https://restic.net) does the storage; this
adds folder triage, drive tracking, scheduling, alerts and checked restores.

## Status

1. Engine, drive tracking, catalog (done)
2. Main window (done): run `SnapKeeper.cmd`
3. Tray icon, scheduling, alerts (done)
4. Full-drive handling, verification schedule, AI review export

## Setup

    python -m venv .venv
    .venv\Scripts\python -m pip install -r requirements.txt

Put `restic.exe` (0.20.0, windows_amd64, from restic's GitHub releases) in `bin\`.
Run the tests from Git Bash with `bash run_tests.sh`. They only use temporary folders.

## Restoring without SnapKeeper

Backups are ordinary restic repositories in `X:\SnapKeeper\repo`, with no password
(anyone holding the drive can read them):

    restic --insecure-no-password -r X:\SnapKeeper\repo snapshots
    restic --insecure-no-password -r X:\SnapKeeper\repo restore "latest:/C/@PHOTOS" --target C:\Restored
