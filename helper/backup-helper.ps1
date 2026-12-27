# Runs as SYSTEM from Program Files, started by the "SnapKeeper Helper" task.
# Does one thing: a restic backup through a Windows shadow copy, so files that
# other programs have open can be read. The request comes from a folder any of
# the user's programs can write to, so nothing in it is trusted: it can't name
# a program or options, and system folders are refused.
param([Parameter(Mandatory)][string]$RequestDir)
$env:PSModulePath = "$PSHOME\Modules"
$ErrorActionPreference = 'Stop'
$out = Join-Path $PSScriptRoot 'out'        # users can read this, not write it
$utf8 = New-Object Text.UTF8Encoding $false
$id = ''
$code = -1
$message = ''

function Test-Plain([string]$Path) {
    # A full local path, with no links anywhere along it.
    if ($Path -notmatch '^[A-Za-z]:\\' -or $Path -match '[\r\n/"<>|?*]' -or $Path -match '\\\.\.?(\\|$)') { return $false }
    $at = [IO.DirectoryInfo]$Path
    while ($at) {
        if (-not $at.Exists) { return $false }
        if ($at.Parent -and ($at.Attributes -band [IO.FileAttributes]::ReparsePoint)) { return $false }
        $at = $at.Parent
    }
    return $true
}

function Test-Overlap([string]$A, [string]$B) {
    $a1 = $A.TrimEnd('\') + '\'; $b1 = $B.TrimEnd('\') + '\'
    $o = [StringComparison]::OrdinalIgnoreCase
    return $a1.StartsWith($b1, $o) -or $b1.StartsWith($a1, $o)
}

try {
    $request = [IO.File]::ReadAllText((Join-Path $RequestDir 'request.json')) | ConvertFrom-Json
    if ([string]$request.id -notmatch '^[0-9a-f]{32}$') { throw 'Bad request id' }
    $id = [string]$request.id
    if ([string]$request.host -notmatch '^[\w-]{1,64}$') { throw 'Bad host name' }
    $repo = [string]$request.repo
    if ($repo -notlike '*\SnapKeeper\repo' -or -not (Test-Plain $repo) -or
        -not [IO.File]::Exists("$repo\config")) { throw 'Not a SnapKeeper repository' }
    $sources = @($request.sources | ForEach-Object { [string]$_ })
    if (-not $sources.Count) { throw 'Nothing to back up' }
    $private = @($env:SystemRoot, $env:ProgramData, "$env:SystemDrive\System Volume Information",
                 "$env:SystemDrive\Recovery")
    foreach ($s in $sources) {
        if (-not (Test-Plain $s)) { throw "Can't use this folder: $s" }
        foreach ($p in $private) { if (Test-Overlap $s $p) { throw "System folders are not allowed: $s" } }
    }
    $patterns = @($request.patterns | ForEach-Object { [string]$_ })
    if ($patterns -match '[\r\n]') { throw 'Bad exclude pattern' }
    [IO.File]::WriteAllLines("$out\include.txt", [string[]]$sources, $utf8)
    [IO.File]::WriteAllLines("$out\exclude.txt", [string[]]$patterns, $utf8)
    [IO.File]::WriteAllText("$out\repo.txt", $repo, $utf8)
    Get-ChildItem env: | Where-Object Name -like 'RESTIC_*' | ForEach-Object { Remove-Item "env:$($_.Name)" }

    $list = @('--insecure-no-password', '--no-cache', '--json', '--repository-file', 'repo.txt',
              'backup', '--use-fs-snapshot', '--verbose=2', '--exclude-cloud-files',
              '--host', [string]$request.host, '--group-by', 'host',
              '--files-from-verbatim', 'include.txt', '--iexclude-file', 'exclude.txt')
    $p = Start-Process -FilePath "$PSScriptRoot\restic.exe" -ArgumentList $list -WorkingDirectory $out `
        -RedirectStandardOutput "$out\stdout.txt" -RedirectStandardError "$out\stderr.txt" `
        -WindowStyle Hidden -PassThru
    $null = $p.Handle       # or ExitCode is lost
    $p.PriorityClass = 'BelowNormal'
    [IO.File]::WriteAllText("$out\started.txt", "$id $PID", $utf8)
    while (-not $p.WaitForExit(400)) {
        $gone = -not (Get-Process -Id ([int]$request.pid) -ErrorAction SilentlyContinue)
        if ($gone -or [IO.File]::Exists((Join-Path $RequestDir 'stop'))) { $p.Kill(); $p.WaitForExit(); break }
    }
    $code = $p.ExitCode
} catch {
    $message = "$_"
}
[IO.File]::WriteAllText("$out\done.json", (@{ id = $id; code = $code; message = $message } | ConvertTo-Json), $utf8)
