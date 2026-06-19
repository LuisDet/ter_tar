@echo off
title SQL Repository Organizer
set "SCRIPT=%TEMP%\sql_organizer_%RANDOM%.ps1"
powershell -NoProfile -Command "$s='%~f0';$l=(Select-String -Path $s -Pattern '__PS_START__' | Select-Object -Last 1).LineNumber;Get-Content $s | Select-Object -Skip $l | Set-Content -Path '%SCRIPT%' -Encoding UTF8"
powershell -NoProfile -ExecutionPolicy Bypass -File "%SCRIPT%"
del "%SCRIPT%" 2>nul
pause
exit /b
__PS_START__

$Host.UI.RawUI.WindowTitle = "SQL Repository Organizer"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

function Write-Banner {
    Write-Host ""
    Write-Host "  ============================================" -ForegroundColor Cyan
    Write-Host "     SQL Repository Organizer" -ForegroundColor Cyan
    Write-Host "     Reorganize mixed SQL into structured folders" -ForegroundColor Cyan
    Write-Host "  ============================================" -ForegroundColor Cyan
    Write-Host ""
    Write-Host "  Target structure: table/ seq/ sf/ sp/ spp/ trg/ pdc/" -ForegroundColor DarkGray
    Write-Host ""
}

function Get-SqlFiles($path) {
    $extensions = @('*.sql', '*.sf', '*.sp', '*.sps', '*.spb', '*.trg', '*.pdc')
    $files = @()
    foreach ($ext in $extensions) {
        $files += Get-ChildItem -Path $path -Filter $ext -File -Recurse -ErrorAction SilentlyContinue
    }
    return $files
}

function Classify-File($file) {
    $content = Get-Content $file.FullName -Raw -ErrorAction SilentlyContinue
    if (-not $content) { return $null }

    $content = $content -replace '--[^\r\n]*', ''
    $content = $content -replace '/\*[\s\S]*?\*/', ''

    $result = @{ Type = ''; ObjName = ''; DestFile = ''; DestSubPath = '' }

    if ($content -imatch 'CREATE\s+(OR\s+REPLACE\s+)?PACKAGE\s+BODY\s+(\w+[\.\w]*)') {
        $raw = $Matches[2]; $name = ($raw -split '\.')[-1]
        $result.Type = 'PACKAGE BODY'
        $result.ObjName = $name
        $result.DestFile = "$name.spb"
        $result.DestSubPath = 'spp'
    }
    elseif ($content -imatch 'CREATE\s+(OR\s+REPLACE\s+)?PACKAGE\s+(\w+[\.\w]*)') {
        $raw = $Matches[2]; $name = ($raw -split '\.')[-1]
        $result.Type = 'PACKAGE SPEC'
        $result.ObjName = $name
        $result.DestFile = "$name.sps"
        $result.DestSubPath = 'spp'
    }
    elseif ($content -imatch 'CREATE\s+(OR\s+REPLACE\s+)?FUNCTION\s+(\w+[\.\w]*)') {
        $raw = $Matches[2]; $name = ($raw -split '\.')[-1]
        $result.Type = 'FUNCTION'
        $result.ObjName = $name
        $result.DestFile = "$name.sf"
        $result.DestSubPath = 'sf'
    }
    elseif ($content -imatch 'CREATE\s+(OR\s+REPLACE\s+)?PROCEDURE\s+(\w+[\.\w]*)') {
        $raw = $Matches[2]; $name = ($raw -split '\.')[-1]
        $result.Type = 'PROCEDURE'
        $result.ObjName = $name
        $result.DestFile = "$name.sp"
        $result.DestSubPath = 'sp'
    }
    elseif ($content -imatch 'CREATE\s+(OR\s+REPLACE\s+)?TRIGGER\s+(\w+[\.\w]*)') {
        $raw = $Matches[2]; $name = ($raw -split '\.')[-1]
        $result.Type = 'TRIGGER'
        $result.ObjName = $name
        $result.DestFile = "$name.trg"
        $result.DestSubPath = 'trg'
    }
    elseif ($content -imatch 'CREATE\s+(OR\s+REPLACE\s+)?SEQUENCE\s+(\w+[\.\w]*)') {
        $raw = $Matches[2]; $name = ($raw -split '\.')[-1]
        $result.Type = 'SEQUENCE'
        $result.ObjName = $name
        $result.DestFile = "$name.sql"
        $result.DestSubPath = 'seq'
    }
    elseif ($content -imatch 'CREATE\s+TABLE\s+(\w+[\.\w]*)') {
        $raw = $Matches[1]; $name = ($raw -split '\.')[-1]
        $result.Type = 'TABLE'
        $result.ObjName = $name
        $result.DestFile = "CREATE.sql"
        $result.DestSubPath = "table\$name"
    }
    elseif ($content -imatch 'ALTER\s+TABLE\s+(\w+[\.\w]*)') {
        $raw = $Matches[1]; $name = ($raw -split '\.')[-1]
        $result.Type = 'ALTER TABLE'
        $result.ObjName = $name
        $result.DestFile = $file.Name
        $result.DestSubPath = "table\$name\ALTER"
    }
    elseif ($content -imatch 'CREATE\s+(OR\s+REPLACE\s+)?(PUBLIC\s+)?SYNONYM\s+\w+[\.\w]*\s+FOR\s+(\w+[\.\w]*)') {
        $raw = $Matches[3]; $name = ($raw -split '\.')[-1]
        $result.Type = 'SYNONYM'
        $result.ObjName = $name
        $result.DestFile = "$name.pdc"
        $result.DestSubPath = 'pdc'
    }
    elseif ($content -imatch '^\s*GRANT\s') {
        $name = [System.IO.Path]::GetFileNameWithoutExtension($file.Name)
        $result.Type = 'GRANT'
        $result.ObjName = $name
        $result.DestFile = "$name.pdc"
        $result.DestSubPath = 'pdc'
    }
    elseif ($content -imatch '(?:INSERT\s+INTO|UPDATE|DELETE\s+FROM)\s+(\w+[\.\w]*)') {
        $raw = $Matches[1]; $name = ($raw -split '\.')[-1]
        $result.Type = 'DML'
        $result.ObjName = $name
        $result.DestFile = $file.Name
        $result.DestSubPath = "table\$name\dml"
    }
    else {
        return $null
    }

    return $result
}

# === MAIN ===

Write-Banner

$source = Read-Host "  Source folder (where mixed SQL files are)"
if (-not (Test-Path $source)) {
    Write-Host "`n  ERROR: Source folder does not exist: $source" -ForegroundColor Red
    Read-Host "`n  Press Enter to exit"
    exit 1
}

$target = Read-Host "  Target folder (where organized structure will be created)"
$schema = Read-Host "  Schema folder name (e.g., mrd)"

$schemaPath = Join-Path $target $schema

Write-Host "`n  Scanning $source ..." -ForegroundColor Yellow

$sqlFiles = Get-SqlFiles $source
Write-Host "  Found $($sqlFiles.Count) SQL files." -ForegroundColor Yellow

if ($sqlFiles.Count -eq 0) {
    Write-Host "`n  No SQL files found in $source" -ForegroundColor Red
    Read-Host "`n  Press Enter to exit"
    exit 0
}

Write-Host "`n  Classifying files...`n" -ForegroundColor Yellow

$classified = @{}
$unclassified = @()
$conflicts = @()

foreach ($file in $sqlFiles) {
    $info = Classify-File $file

    if ($info) {
        $type = $info.Type
        if (-not $classified.ContainsKey($type)) {
            $classified[$type] = @()
        }
        $destPath = Join-Path $schemaPath (Join-Path $info.DestSubPath $info.DestFile)
        $classified[$type] += [PSCustomObject]@{
            Source  = $file.FullName
            Dest    = $destPath
            Name    = $info.ObjName
            Type    = $type
        }

        if (Test-Path $destPath) {
            $conflicts += [PSCustomObject]@{
                Source = $file.FullName
                Dest   = $destPath
            }
        }
    }
    else {
        $unclassified += $file
    }
}

# Display summary
Write-Host "  +-------------------+-------+" -ForegroundColor Cyan
Write-Host "  | Object Type       | Count |" -ForegroundColor Cyan
Write-Host "  +-------------------+-------+" -ForegroundColor Cyan

$total = 0
$typeOrder = @('TABLE', 'ALTER TABLE', 'SEQUENCE', 'FUNCTION', 'PROCEDURE', 'PACKAGE SPEC', 'PACKAGE BODY', 'TRIGGER', 'SYNONYM', 'GRANT', 'DML')
foreach ($type in $typeOrder) {
    if ($classified.ContainsKey($type)) {
        $count = $classified[$type].Count
        $total += $count
        $padded = $type.PadRight(17)
        $paddedCount = $count.ToString().PadLeft(5)
        Write-Host "  | $padded | $paddedCount |" -ForegroundColor White
    }
}
Write-Host "  +-------------------+-------+" -ForegroundColor Cyan
$paddedTotal = $total.ToString().PadLeft(5)
Write-Host "  | TOTAL CLASSIFIED  | $paddedTotal |" -ForegroundColor Green
Write-Host "  +-------------------+-------+" -ForegroundColor Cyan

if ($unclassified.Count -gt 0) {
    Write-Host "`n  UNCLASSIFIED FILES ($($unclassified.Count)):" -ForegroundColor Red
    foreach ($f in $unclassified) {
        Write-Host "    - $($f.Name)" -ForegroundColor DarkRed
    }
}

if ($conflicts.Count -gt 0) {
    Write-Host "`n  WARNING: $($conflicts.Count) destination files already exist (will be overwritten)" -ForegroundColor Yellow
}

# Show preview
Write-Host "`n  Preview of file mapping:" -ForegroundColor Cyan
Write-Host "  ------------------------" -ForegroundColor DarkGray
foreach ($type in $typeOrder) {
    if ($classified.ContainsKey($type)) {
        Write-Host "`n  [$type]" -ForegroundColor Yellow
        foreach ($item in $classified[$type]) {
            $srcName = Split-Path $item.Source -Leaf
            $relDest = $item.Dest.Replace($target, '')
            Write-Host "    $srcName -> $relDest" -ForegroundColor DarkGray
        }
    }
}

# Confirm
Write-Host ""
$confirm = Read-Host "  Proceed with reorganization? (Y/N)"
if ($confirm -notin @('Y', 'y', 'YES', 'yes')) {
    Write-Host "`n  Cancelled." -ForegroundColor Red
    Read-Host "`n  Press Enter to exit"
    exit 0
}

# Create directories and copy files
Write-Host "`n  Organizing files..." -ForegroundColor Yellow

$moved = 0
$errors = 0

foreach ($type in $classified.Keys) {
    foreach ($item in $classified[$type]) {
        try {
            $destDir = Split-Path $item.Dest -Parent
            if (-not (Test-Path $destDir)) {
                New-Item -ItemType Directory -Path $destDir -Force | Out-Null
            }
            Copy-Item -Path $item.Source -Destination $item.Dest -Force
            $moved++
            $srcName = Split-Path $item.Source -Leaf
            Write-Host "    [OK] $srcName" -ForegroundColor DarkGreen
        }
        catch {
            $errors++
            Write-Host "    [FAIL] $($item.Source): $_" -ForegroundColor Red
        }
    }
}

# Create empty subdirectories for each table
$tableNames = @()
foreach ($type in @('TABLE', 'ALTER TABLE', 'DML')) {
    if ($classified.ContainsKey($type)) {
        foreach ($item in $classified[$type]) {
            if ($item.Name -notin $tableNames) {
                $tableNames += $item.Name
            }
        }
    }
}

if ($tableNames.Count -gt 0) {
    Write-Host "`n  Creating table subdirectories..." -ForegroundColor Yellow
    foreach ($tableName in $tableNames) {
        $tablePath = Join-Path $schemaPath "table\$tableName"
        foreach ($subdir in @('ALTER', 'INDEX', 'DML')) {
            $subdirPath = Join-Path $tablePath $subdir
            if (-not (Test-Path $subdirPath)) {
                New-Item -ItemType Directory -Path $subdirPath -Force | Out-Null
            }
        }
        Write-Host "    [OK] $tableName (ALTER, INDEX, DML)" -ForegroundColor DarkGreen
    }
}

Write-Host ""
Write-Host "  ============================================" -ForegroundColor Green
Write-Host "  Done!" -ForegroundColor Green
Write-Host "    Files organized: $moved" -ForegroundColor Green
Write-Host "    Errors: $errors" -ForegroundColor $(if ($errors -gt 0) { 'Red' } else { 'Green' })
Write-Host "    Unclassified: $($unclassified.Count)" -ForegroundColor $(if ($unclassified.Count -gt 0) { 'Yellow' } else { 'Green' })
Write-Host "    Output: $schemaPath" -ForegroundColor Cyan
Write-Host "  ============================================" -ForegroundColor Green

Read-Host "`n  Press Enter to exit"
