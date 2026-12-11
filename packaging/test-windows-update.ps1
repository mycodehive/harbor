$ErrorActionPreference = 'Stop'
Set-Location (Join-Path $PSScriptRoot '..')
$Version = (Get-Content VERSION -Raw).Trim()
$Previous = '0.1.5'
$State = Join-Path $env:LOCALAPPDATA 'HarborSSH/updates'
$OfferPath = Join-Path $State 'notification.json'
$ActivePath = Join-Path $State 'active-version'
if ((Test-Path $OfferPath) -or (Test-Path $ActivePath)) {
    throw 'This integration test requires a fresh Windows user.'
}
$Fixture = Join-Path $env:RUNNER_TEMP 'harbor-update-fixture'
Expand-Archive "dist/harbor-ssh-$Version-windows-x64.zip" -DestinationPath $Fixture
$App = Join-Path $Fixture 'Harbor-SSH/Harbor-SSH.exe'
# The actual release executable checks the current public release as though
# it were an older installation. The artifact itself keeps its real version.
[IO.File]::WriteAllText((Join-Path $Fixture 'Harbor-SSH/_internal/VERSION'), '0.1.4')
$Process = Start-Process $App -PassThru

function Find-UpdateButton {
    $Root = [System.Windows.Automation.AutomationElement]::RootElement
    $Button = [System.Windows.Automation.PropertyCondition]::new(
        [System.Windows.Automation.AutomationElement]::NameProperty, '업데이트')
    $Control = [System.Windows.Automation.PropertyCondition]::new(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        [System.Windows.Automation.ControlType]::Button)
    $Condition = [System.Windows.Automation.AndCondition]::new($Button, $Control)
    foreach ($Shell in @(Get-Process -Name ShellExperienceHost,WindowsInternal.ComposableShell.Experiences.TextInput.InputApp,explorer -ErrorAction SilentlyContinue)) {
        $Owner = [System.Windows.Automation.PropertyCondition]::new(
            [System.Windows.Automation.AutomationElement]::ProcessIdProperty, [int]$Shell.Id)
        $Windows = $Root.FindAll([System.Windows.Automation.TreeScope]::Children, $Owner)
        foreach ($Window in $Windows) {
            $Match = $Window.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $Condition)
            if ($Match) { return $Match }
        }
    }
    return $null
}

try {
    $Deadline = [DateTime]::UtcNow.AddSeconds(45)
    while (!(Test-Path $OfferPath) -and !$Process.HasExited -and [DateTime]::UtcNow -lt $Deadline) {
        Start-Sleep -Milliseconds 400
    }
    if (!(Test-Path $OfferPath)) { throw 'The app did not register a Windows update notification offer.' }
    $Offer = Get-Content $OfferPath -Raw | ConvertFrom-Json
    if ($Offer.version -ne $Previous) { throw "Unexpected release offered: $($Offer.version)" }
    Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
    $Activated = $false
    foreach ($Attempt in 1..6) {
        try {
            $Button = Find-UpdateButton
            if ($Button) {
                $Button.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
                $Activated = $true
                Write-Host 'Mode: Windows notification button invoked through UI Automation'
                break
            }
        } catch {
            Write-Host "Notification control was unavailable: $($_.Exception.Message)"
        }
        Start-Sleep -Milliseconds 350
    }
    if (!$Activated) {
        # Some hosted Windows Server sessions expose no desktop toast controls.
        # Use ShellExecute on the exact action URI to exercise the same native
        # protocol registration and the real installer executable in that case.
        Write-Host 'Mode: Windows Shell protocol activation; notification button not accessible on the runner'
        Start-Process "harbor-ssh-update://install/$($Offer.token)"
    }
    $Deadline = [DateTime]::UtcNow.AddSeconds(95)
    while (!(Test-Path $ActivePath) -and [DateTime]::UtcNow -lt $Deadline) {
        Start-Sleep -Milliseconds 500
    }
    if (!(Test-Path $ActivePath) -or (Get-Content $ActivePath -Raw).Trim() -ne $Previous) {
        throw 'Windows update activation did not install and activate the expected version.'
    }
    $Installed = Join-Path $State "versions/$Previous/Harbor-SSH.exe"
    if (!(Test-Path $Installed)) { throw 'Installed Windows executable is missing.' }
    Write-Host "Verified real Windows installation of v$Previous and next-start activation state."
} finally {
    if (!$Process.HasExited) { Stop-Process -Id $Process.Id -ErrorAction SilentlyContinue }
}
