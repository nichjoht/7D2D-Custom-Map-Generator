param(
    [string]$GameFolder = 'C:\Program Files (x86)\Steam\steamapps\common\7 Days To Die'
)
$ErrorActionPreference = 'Stop'
$sdk = (& dotnet --list-sdks | Select-Object -Last 1)
if (-not $sdk -or $sdk -notmatch '^([\d.]+) \[(.+)\]$') {
    throw 'A .NET SDK is required to rebuild WorldBridge.dll.'
}
$compiler = Join-Path $Matches[2] "$($Matches[1])\Roslyn\bincore\csc.dll"
$managed = Join-Path $GameFolder '7DaysToDie_Data\Managed'
$references = Get-ChildItem -LiteralPath $managed -Filter '*.dll' |
    ForEach-Object { '/reference:' + $_.FullName }
$harmony = Join-Path $GameFolder 'Mods\0_TFP_Harmony\0Harmony.dll'
& dotnet $compiler /nologo /noconfig /nostdlib+ /target:library /optimize+ `
    "/out:$PSScriptRoot\WorldBridge.dll" $references "/reference:$harmony" "$PSScriptRoot\WorldBridge.cs"
if ($LASTEXITCODE -ne 0) { throw 'WorldBridge compilation failed.' }
