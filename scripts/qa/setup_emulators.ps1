<#
.SYNOPSIS
  Lets a CI runner service start and stop the QA emulators (MuMu Player 12) of this PC.

.DESCRIPTION
  A runner service has no desktop, so an emulator it starts itself gets no window and no GPU. This makes two scheduled tasks of the
  current user, "\QA\Emulators up" and "\QA\Emulators down", with one fixed command each, and allows the runner's account to start
  them (nothing else). They work while this user is logged on (a locked screen is fine). Run it once, as that user.

    powershell -File setup_emulators.ps1 -Names "QA,QA 2"
    powershell -File setup_emulators.ps1 -Remove

  CI then calls:  schtasks /run /tn "\QA\Emulators up"
  Prints the emulators' adb addresses, for the QA_DEVICES variable.
#>
param(
    [string]$Names = "QA",
    [string]$Runner = "NT AUTHORITY\NETWORK SERVICE",
    [string]$Manager = "C:\Program Files\Netease\MuMuPlayerGlobal-12.0\nx_main\MuMuManager.exe",
    [switch]$Remove
)
$ErrorActionPreference = "Stop"
$folder = "\QA\"
$up, $down = "Emulators up", "Emulators down"

if ($Remove) {
    foreach ($name in $up, $down) { Unregister-ScheduledTask -TaskPath $folder -TaskName $name -Confirm:$false -ErrorAction SilentlyContinue }
    "Removed"; return
}
if (-not (Test-Path $Manager)) { throw "MuMuManager.exe not found, see -Manager" }

# By name, never by number: the numbers of other people's emulators are easy to hit.
$players = (& $Manager info -v all | Out-String | ConvertFrom-Json).PSObject.Properties.Value
$chosen = foreach ($name in $Names.Split(",").Trim()) {
    $match = @($players | Where-Object { $_.name -ceq $name })
    if ($match.Count -ne 1) { throw "Need exactly one emulator named '$name', found $($match.Count)" }
    $match[0]
}
$index = ($chosen | ForEach-Object { $_.index }) -join ","

$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 5) -MultipleInstances IgnoreNew
foreach ($task in @(@($up, "launch"), @($down, "shutdown"))) {
    $action = New-ScheduledTaskAction -Execute $Manager -Argument "control -v $index $($task[1])"
    Register-ScheduledTask -TaskPath $folder -TaskName $task[0] -Action $action -Principal $principal -Settings $settings -Force `
        -Description "QA bot: emulators $Names, started by the CI runner (unity-build-workflows, docs/QA.md)" | Out-Null
}

# Read and run for the runner's account; the rest stays as it is.
$sid = (New-Object Security.Principal.NTAccount($Runner)).Translate([Security.Principal.SecurityIdentifier]).Value
$service = New-Object -ComObject Schedule.Service
$service.Connect()
foreach ($name in $up, $down) {
    $task = $service.GetFolder($folder.TrimEnd("\")).GetTask($name)
    $sddl = $task.GetSecurityDescriptor(4)
    if ($sddl -notmatch [regex]::Escape($sid)) { $task.SetSecurityDescriptor("$sddl(A;;GRGX;;;$sid)", 0) }
}
"Tasks made for: $(($chosen | ForEach-Object { "$($_.name) (number $($_.index))" }) -join ', ')"
"Allowed to start them: $Runner"
"QA_DEVICES=$(($chosen | ForEach-Object { "127.0.0.1:$(16384 + 32 * [int]$_.index)" }) -join ',')"
