[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidateSet('Backup','Verify','RestoreTo')][string]$Mode,
    [Parameter(Mandatory)][string]$Backup,
    [string]$Source = "$env:APPDATA\PySufler-2.4-Preview-2\PySufler",
    [string]$Target
)

$ErrorActionPreference = 'Stop'

function LocalPath([string]$Path) {
    $resolved = [IO.Path]::GetFullPath($Path)
    if ($resolved -notmatch '^[A-Za-z]:\\.+' -or $resolved.Substring(3).Trim([char]'\') -eq '') {
        throw 'Use an explicit local directory, below the drive root.'
    }
    return $resolved.TrimEnd([char]'\')
}

function AssertOrdinaryPath([string]$Path) {
    $cursor = $Path
    while ($cursor) {
        if (Test-Path -LiteralPath $cursor) {
            $item = Get-Item -LiteralPath $cursor -Force
            if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
                throw 'Junctions, symbolic links and placeholders are unsupported.'
            }
        }
        $cursor = [IO.Path]::GetDirectoryName($cursor)
    }
}

function AssertDistinct([string]$First,[string]$Second) {
    $comparison = [StringComparison]::OrdinalIgnoreCase
    if ($First.Equals($Second,$comparison) -or $First.StartsWith("$Second\",$comparison) -or
        $Second.StartsWith("$First\",$comparison)) {
        throw 'The source and destination must be separate directories.'
    }
}

function Inventory([string]$Root) {
    AssertOrdinaryPath $Root
    $pending = [Collections.Generic.Stack[string]]::new()
    $pending.Push($Root)
    $files = [ordered]@{}
    while ($pending.Count) {
        foreach ($item in Get-ChildItem -LiteralPath ($pending.Pop()) -Force) {
            if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
                throw 'The snapshot contains a junction, symbolic link or placeholder.'
            }
            if ($item.PSIsContainer) {
                $pending.Push($item.FullName)
            } else {
                $files[$item.FullName.Substring($Root.Length + 1)] = (Get-FileHash -LiteralPath $item.FullName -Algorithm SHA256).Hash
            }
        }
    }
    return $files
}

function AssertMatching($Expected,$Actual) {
    if ($Expected.Count -ne $Actual.Count) { throw 'Inventory size differs.' }
    foreach ($relative in $Actual.Keys) {
        if ($Expected[$relative] -ne $Actual[$relative]) { throw 'Snapshot checksum mismatch.' }
    }
}

function CopyChecked([string]$From,[string]$To,$Files) {
    AssertOrdinaryPath $To
    if (Test-Path -LiteralPath $To) { throw 'Destination already exists. Select a new directory.' }
    New-Item -ItemType Directory -Path $To | Out-Null
    foreach ($relative in $Files.Keys) {
        $destination = Join-Path $To $relative
        [IO.Directory]::CreateDirectory((Split-Path -Parent $destination)) | Out-Null
        Copy-Item -LiteralPath (Join-Path $From $relative) -Destination $destination -ErrorAction Stop
    }
    AssertMatching $Files (Inventory $To)
}

$backupPath = LocalPath $Backup
AssertOrdinaryPath $backupPath
$dataPath = Join-Path $backupPath 'data'
$manifest = Join-Path $backupPath 'manifest.json'

if ($Mode -eq 'Backup') {
    $sourcePath = LocalPath $Source
    AssertDistinct $sourcePath $backupPath
    if (!(Test-Path -LiteralPath $sourcePath -PathType Container)) { throw 'Source directory is missing.' }
    if (Test-Path -LiteralPath $backupPath) { throw 'Backup directory already exists.' }
    $files = Inventory $sourcePath
    if (!$files.Count) { throw 'Source contains no files.' }
    New-Item -ItemType Directory -Path $backupPath | Out-Null
    CopyChecked $sourcePath $dataPath $files
    AssertMatching $files (Inventory $sourcePath)
    $rows = foreach ($relative in $files.Keys) { @{name=$relative;sha256=$files[$relative]} }
    @{schema=1;files=@($rows)} | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $manifest -Encoding UTF8
} else {
    AssertOrdinaryPath $manifest
    if (!(Test-Path -LiteralPath $dataPath -PathType Container)) { throw 'Snapshot data is missing.' }
    $saved = Get-Content -LiteralPath $manifest -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($saved.schema -ne 1 -or !$saved.files) { throw 'Invalid snapshot manifest.' }
    $expected = @{}
    foreach ($row in $saved.files) {
        if (!($row.name -is [string]) -or $row.sha256 -notmatch '^[0-9A-Fa-f]{64}$' -or
            $expected.ContainsKey($row.name)) { throw 'Invalid snapshot manifest entry.' }
        $expected[$row.name] = $row.sha256
    }
    $files = Inventory $dataPath
    AssertMatching $expected $files
    if ($Mode -eq 'RestoreTo') {
        if (!$Target) { throw 'Specify a new target directory.' }
        $targetPath = LocalPath $Target
        AssertDistinct $backupPath $targetPath
        CopyChecked $dataPath $targetPath $files
    }
}

Write-Output ("{0}: verified {1} files" -f $Mode,$files.Count)
