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

The **Setups** tab saves your folder decisions, what goes on each drive and the daily
schedule under a name, and brings them back later.

When a drive fills up, SnapKeeper asks whether to remove its oldest snapshots or retire
it. Once a week it reads back a tenth of each drive's backups and test-restores a few
files. **List what isn't backed up** on the Folders tab writes names, sizes and dates to
`data\review`, to look through for anything important.

Backups are ordinary restic repositories in `X:\SnapKeeper\repo` (or
`X:\Your folder\SnapKeeper\repo`, if you chose a folder when setting up the drive), with no password
(anyone holding the drive can read them):

    restic --insecure-no-password -r X:\SnapKeeper\repo snapshots
    restic --insecure-no-password -r X:\SnapKeeper\repo restore "latest:/C/@PHOTOS" --target C:\Restored

## Open files

The Schedule tab can install an optional helper (`helper\`) that backs up through a
Windows shadow copy, so files open in other programs are included. It lives in
`C:\Program Files\SnapKeeper Helper`, runs as a scheduled task only when asked, and
accepts nothing but a list of folders to back up. Untick the option to remove it.
If it can't run, backups carry on without it.
