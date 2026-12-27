param(
    [string] $Python = 'python',
    [string] $SolidWorksInterop,
    [switch] $HelperOnly,
    [switch] $SkipSolidWorksHelper
)

$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    if ($HelperOnly -and $SkipSolidWorksHelper) {
        throw 'HelperOnly requires the SOLIDWORKS helper.'
    }

    $helper = Join-Path $PSScriptRoot 'PackModel.exe'
    if (-not $SkipSolidWorksHelper) {
        if (-not $SolidWorksInterop) {
            $SolidWorksInterop = Get-ItemProperty 'HKLM:\SOFTWARE\SOLIDWORKS\SOLIDWORKS*\Setup' -ErrorAction SilentlyContinue |
                ForEach-Object {
                    if ($_.'SOLIDWORKS Folder') {
                        Join-Path $_.'SOLIDWORKS Folder' 'SolidWorks.Interop.sldworks.dll'
                    }
                } |
                Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } |
                Select-Object -First 1
        }
        if (-not $SolidWorksInterop -or -not (Test-Path -LiteralPath $SolidWorksInterop -PathType Leaf)) {
            throw 'Provide -SolidWorksInterop or use -SkipSolidWorksHelper for the DXF-only build.'
        }
        $compiler = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
        if (-not (Test-Path -LiteralPath $compiler -PathType Leaf)) { throw '.NET Framework x64 compiler not found.' }

        # Embed the COM type metadata so a third-party interop DLL is not distributed.
        $interop = (Resolve-Path -LiteralPath $SolidWorksInterop).Path
        & $compiler /nologo /optimize+ /platform:x64 /target:exe "/link:$interop" "/out:$helper" PackModel.cs
        if ($LASTEXITCODE -ne 0) { throw 'Failed to build PackModel.exe.' }
    }

    if ($HelperOnly) { return }

    $options = @(
        '--noconfirm', '--windowed', '--name', 'HoleAssistant', '--icon', (Join-Path $PSScriptRoot 'workbench.ico'),
        '--specpath', 'build', '--workpath', 'build\pyinstaller', '--distpath', 'dist',
        '--add-data', "$PSScriptRoot\initial.json;.",
        '--add-data', "$PSScriptRoot\workbench.ico;.",
        '--add-data', "$PSScriptRoot\web;web"
    )
    if (-not $SkipSolidWorksHelper) {
        $options += @('--add-binary', "$helper;.")
    }

    & $Python -m PyInstaller @options desk.py
    if ($LASTEXITCODE -ne 0) { throw 'PyInstaller build failed.' }
    Get-Item -LiteralPath 'dist\HoleAssistant\HoleAssistant.exe'
}
finally { Pop-Location }
