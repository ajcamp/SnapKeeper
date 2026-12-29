# SnapKeeper

A Windows backup program: [restic](https://restic.net) does the storage; this
adds folder triage, drive tracking, scheduling, alerts and checked restores.

## Setup

Needs Windows and Python 3.13 or later.

    python -m venv .venv
    .venv\Scripts\python -m pip install -r requirements.txt

Put `restic.exe` (0.20.0, windows_amd64, from restic's GitHub releases) in `bin\`.
Then start it with `SnapKeeper.cmd`.

Run the tests from Git Bash with `bash run_tests.sh`. They only use temporary folders.

## Using it

Tick the folders to back up on the **Folders** tab (a grey tick means only part of a
folder is included, a red box means you haven't decided, and **Exclude** settles the ones you don't want), set up a USB drive or card on the
**Drives** tab, then choose **Back up now**. After that it backs up every day. New folders
are never backed up until you decide about them. The tray icon is green when all is well,
yellow when something needs you, and red when backups have a problem.

The **Setups** tab saves your folder decisions, what goes on each drive and the daily
schedule under a name, and brings them back later.

When a drive fills up, SnapKeeper asks whether to remove its oldest snapshots or retire
it. Once a week it reads back a tenth of each drive's backups and test-restores a few
files. **List what isn't backed up** on the Folders tab writes names, sizes and dates to
`data\review`, to look through for anything important.

The **Restore** tab runs from older to newer, left to right: the list of backups, the files
in the one you choose, and the PC as it is now. The last two are lined up side by side, with
blanks where one has nothing. The colours say what has happened on the PC since that backup:
green (+) added, yellow (~) modified, red (−) deleted. Searching lists only the backups that
have a match.

Restoring never deletes files that aren't in the backup. If you restore to the original
place, it first lists what would be replaced, and copies the current versions to
`SnapKeeper Restored\Replaced <date and time>` in your user folder. Those copies are yours
to delete.

## Restoring without SnapKeeper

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

## License

[MIT](LICENSE): free to use, change and share. It comes with no warranty, so test your
restores. restic is a separate program with its own license.
