# Installs or removes the helper. Needs administrator rights.
param([string]$RequestDir, [string]$UserSid, [string]$Log, [switch]$Remove)
$env:PSModulePath = "$PSHOME\Modules"
$ErrorActionPreference = 'Stop'
$name = 'SnapKeeper Helper'
$to = Join-Path $env:ProgramFiles $name
$resticHash = '2683eb2b061f11568b9132ac0242f183ba4b3a0ed7630f1186a57e889c82a0e2'
try {
    $service = New-Object -ComObject Schedule.Service
    $service.Connect()
    $root = $service.GetFolder('\')
    try { $root.GetTask($name).Stop(0); Start-Sleep 1; $root.DeleteTask($name, 0) } catch { }
    if (Test-Path -LiteralPath $to) { Remove-Item -LiteralPath $to -Recurse -Force }
    if (-not $Remove) {
        if ($UserSid -notmatch '^S-1-[\d-]+$') { throw 'Bad user id' }
        if ($RequestDir -match '["\r\n]') { throw 'Bad request folder' }
        # Program Files gives users read access only; out\ inherits that.
        $null = New-Item -ItemType Directory $to, "$to\out"
        Copy-Item -LiteralPath "$PSScriptRoot\backup-helper.ps1" $to
        Copy-Item -LiteralPath "$PSScriptRoot\..\bin\restic.exe" $to
        if ((Get-FileHash -LiteralPath "$to\restic.exe" -Algorithm SHA256).Hash -ne $resticHash) {
            throw 'restic.exe is not the expected version' }
        $task = $service.NewTask(0)
        $task.RegistrationInfo.Description = 'Lets SnapKeeper back up files that are open in other programs.'
        $task.Principal.UserId = 'S-1-5-18'
        $task.Principal.RunLevel = 1
        $task.Settings.ExecutionTimeLimit = 'PT0S'
        $task.Settings.DisallowStartIfOnBatteries = $false
        $task.Settings.StopIfGoingOnBatteries = $false
        $task.Settings.MultipleInstances = 2
        $action = $task.Actions.Create(0)
        $action.Path = "$PSHOME\powershell.exe"
        $action.Arguments = "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$to\backup-helper.ps1`" -RequestDir `"$RequestDir`""
        # Administrators control the task; this user may only see and start it.
        $sddl = "D:P(A;;FA;;;BA)(A;;FA;;;SY)(A;;GRGX;;;$UserSid)"
        $null = $root.RegisterTaskDefinition($name, $task, 6, 'SYSTEM', $null, 5, $sddl)
    }
    $result = 'ok'
} catch {
    $result = "$_"
    if (-not $Remove -and (Test-Path -LiteralPath $to)) { Remove-Item -LiteralPath $to -Recurse -Force -ErrorAction SilentlyContinue }
}
if ($Log) { [IO.File]::WriteAllText($Log, $result) }
if ($result -ne 'ok') { exit 1 }
