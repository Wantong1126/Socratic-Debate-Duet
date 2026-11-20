[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [ValidateSet('A', 'B')]
    [string]$Instance,

    [string]$GuiDirectory = 'D:\OpenBCI\OpenBCI_GUI'
)

$ErrorActionPreference = 'Stop'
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
Write-Output ('OpenBCI GUI {0} started (PID {1}).' -f $Instance, $guiProcess.Id)
