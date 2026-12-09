[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [ValidateSet('A', 'B')]
    [string]$Instance,

    [string]$GuiDirectory
)

$ErrorActionPreference = 'Stop'
$setup = @{
    A = @{ Version = 'v6.0.0-beta.1'; SerialPort = 'COM3'; Stream = 'participant_A' }
    B = @{ Version = 'v5.0.8'; SerialPort = 'COM4'; Stream = 'participant_B' }
}[$Instance]
if (-not $GuiDirectory) {
    $GuiDirectory = "D:\OpenBCI\OpenBCI_GUI_$($setup.Version)"
}
$appDirectory = (Resolve-Path -LiteralPath $GuiDirectory).Path
$java = Join-Path $appDirectory 'java\bin\javaw.exe'
$libraryDirectory = Join-Path $appDirectory 'lib'
$nativeDirectory = Join-Path ([System.IO.Path]::GetTempPath()) "OpenBCI_GUI_JNA_$Instance"
[void][System.IO.Directory]::CreateDirectory($nativeDirectory)

# BrainFlow extracts fixed DLL names into jna.tmpdir. Each GUI needs its own folder.
$javaArguments = @(
    '-Djna.nosys=true'
    ('"-Djava.library.path={0}"' -f $libraryDirectory)
    ('"-Djna.tmpdir={0}"' -f $nativeDirectory)
    '-cp'
    ('"{0}"' -f (Join-Path $libraryDirectory '*'))
    'OpenBCI_GUI'
)

$guiProcess = Start-Process -FilePath $java -ArgumentList $javaArguments -WorkingDirectory $appDirectory -PassThru
Write-Output ('Layer {0} (PID {1}): select {2}, then publish TimeSeriesRaw as {3}.' -f
    $Instance, $guiProcess.Id, $setup.SerialPort, $setup.Stream)
