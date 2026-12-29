[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidateSet('Backup','Verify','RestoreTo')][string]$Mode,
    [Parameter(Mandatory)][string]$Backup,
    [string]$Source = "$env:APPDATA\PySufler-2.4\PySufler",
    [string]$Target,
    [switch]$IncludeMeetingLibraries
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

function ReadInventory($Rows) {
    $result = @{}
    foreach ($row in $Rows) {
        if (!($row.name -is [string]) -or $row.sha256 -notmatch '^[0-9A-Fa-f]{64}$' -or
            $result.ContainsKey($row.name)) { throw 'Invalid snapshot manifest entry.' }
        $result[$row.name] = $row.sha256
    }
    return $result
}

$partitionPattern = '^(personal|work)-[0-9a-f]{24}$'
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
    $libraries = @()
    $locations = Join-Path $sourcePath 'meeting_folders.json'
    if ($IncludeMeetingLibraries -and (Test-Path -LiteralPath $locations)) {
        $mapping = Get-Content -LiteralPath $locations -Raw -Encoding UTF8 | ConvertFrom-Json
        foreach ($entry in $mapping.PSObject.Properties) {
            if ($entry.Name -cnotmatch $partitionPattern -or !($entry.Value -is [string])) {
                throw 'Invalid meeting library mapping.'
            }
            $library = Join-Path (LocalPath $entry.Value) "PySufler-Meetings\$($entry.Name)"
            AssertDistinct $library $backupPath
            $destination = Join-Path $backupPath "libraries\$($entry.Name)"
            $libraryFiles = Inventory $library
            CopyChecked $library $destination $libraryFiles
            AssertMatching $libraryFiles (Inventory $library)
            $libraryRows = foreach ($relative in $libraryFiles.Keys) {
                @{name=$relative;sha256=$libraryFiles[$relative]}
            }
            $libraries += @{partition=$entry.Name;files=@($libraryRows)}
        }
    }
    @{schema=2;files=@($rows);libraries=$libraries} | ConvertTo-Json -Depth 6 |
        Set-Content -LiteralPath $manifest -Encoding UTF8
} else {
    AssertOrdinaryPath $manifest
    if (!(Test-Path -LiteralPath $dataPath -PathType Container)) { throw 'Snapshot data is missing.' }
    $saved = Get-Content -LiteralPath $manifest -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($saved.schema -notin 1,2 -or !$saved.files) { throw 'Invalid snapshot manifest.' }
    $libraryCopies = @{}
    foreach ($item in $saved.libraries) {
        if ($item.partition -cnotmatch $partitionPattern -or $libraryCopies.ContainsKey($item.partition)) {
            throw 'Invalid meeting library manifest.'
        }
        $library = Join-Path $backupPath "libraries\$($item.partition)"
        $inventory = Inventory $library
        AssertMatching (ReadInventory $item.files) $inventory
        $libraryCopies[$item.partition] = $inventory
    }
    $files = Inventory $dataPath
    AssertMatching (ReadInventory $saved.files) $files
    if ($Mode -eq 'RestoreTo') {
        if (!$Target) { throw 'Specify a new target directory.' }
        $targetPath = LocalPath $Target
        AssertDistinct $backupPath $targetPath
        CopyChecked $dataPath $targetPath $files
        if ($libraryCopies.Count) {
            $parent = Join-Path $targetPath ('restored-meeting-libraries-' + [guid]::NewGuid().ToString('N'))
            $mapPath = Join-Path $targetPath 'meeting_folders.json'
            $mapping = Get-Content -LiteralPath $mapPath -Raw -Encoding UTF8 | ConvertFrom-Json
            $relocated = [ordered]@{}
            foreach ($entry in $mapping.PSObject.Properties) {
                if (!$libraryCopies.ContainsKey($entry.Name)) { throw 'Missing meeting library snapshot.' }
                $from = Join-Path $backupPath "libraries\$($entry.Name)"
                $to = Join-Path $parent "PySufler-Meetings\$($entry.Name)"
                CopyChecked $from $to $libraryCopies[$entry.Name]
                $relocated[$entry.Name] = $parent
            }
            [IO.File]::WriteAllText($mapPath, (ConvertTo-Json -InputObject $relocated))
        }
    }
}

Write-Output ("{0}: verified {1} files" -f $Mode,$files.Count)
