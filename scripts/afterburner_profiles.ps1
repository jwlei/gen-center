<#
Lets the panel switch MSI Afterburner's profile without a UAC prompt (panel/gpu_guard.py apply_profile).

Afterburner needs administrator rights and the panel has none, so this makes one scheduled task per profile,
"gen-center\Afterburner Profile1" to "Profile5", that runs MSIAfterburner.exe -ProfileN with them. Started while
Afterburner runs, it hands the profile to the running one, which applies it. Run once; it asks for administrator
rights itself. Running it again replaces the tasks.

It also makes "gen-center\Afterburner at logon", which applies -LogonProfile (default 3) shortly after you sign in, so
the PC always starts on that profile, whichever one Afterburner applied last.

    powershell -ExecutionPolicy Bypass -File scripts\afterburner_profiles.ps1 [-LogonProfile 3] [-Remove]
#>
param(
    [ValidateRange(1, 5)][int]$LogonProfile = 3,
    [switch]$Remove
)
$ErrorActionPreference = "Stop"

$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) {
    $arguments = @("-ExecutionPolicy", "Bypass", "-NoExit", "-File", "`"$PSCommandPath`"", "-LogonProfile", $LogonProfile)
    if ($Remove) { $arguments += "-Remove" }
    Start-Process powershell.exe -Verb RunAs -ArgumentList $arguments
    return
}

$folder = "\gen-center\"
if ($Remove) {
    Get-ScheduledTask -TaskPath $folder -ErrorAction SilentlyContinue |
        Where-Object TaskName -like "Afterburner*" |
        Unregister-ScheduledTask -Confirm:$false
    Write-Host "Removed the Afterburner profile tasks."
    return
}

$exe = @("${env:ProgramFiles(x86)}\MSI Afterburner\MSIAfterburner.exe", "$env:ProgramFiles\MSI Afterburner\MSIAfterburner.exe") |
    Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $exe) { throw "MSIAfterburner.exe was not found in Program Files." }

# The signed-in user (not the administrator who may have been asked for rights), with their highest rights.
$user = (Get-CimInstance Win32_ComputerSystem).UserName
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Highest
# Parallel: a task that started Afterburner itself stays running as long as it does, and must not hold up the next.
$settings = New-ScheduledTaskSettingsSet -MultipleInstances Parallel -ExecutionTimeLimit 0 `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries

foreach ($n in 1..5) {
    $action = New-ScheduledTaskAction -Execute $exe -Argument "/s -Profile$n" -WorkingDirectory (Split-Path $exe)
    Register-ScheduledTask -TaskPath $folder -TaskName "Afterburner Profile$n" -Action $action -Principal $principal `
        -Settings $settings -Description "gen-center: applies MSI Afterburner's profile $n." -Force | Out-Null
}

# After Afterburner's own logon task has started it.
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$trigger.Delay = "PT30S"
$action = New-ScheduledTaskAction -Execute $exe -Argument "/s -Profile$LogonProfile" -WorkingDirectory (Split-Path $exe)
Register-ScheduledTask -TaskPath $folder -TaskName "Afterburner at logon" -Action $action -Trigger $trigger `
    -Principal $principal -Settings $settings -Description "gen-center: MSI Afterburner's profile $LogonProfile at sign-in." -Force | Out-Null

Write-Host "Made the tasks in Task Scheduler > gen-center for $user. The panel now switches Afterburner's profile"
Write-Host "without asking, and the PC starts on profile $LogonProfile."
