param(
    [string] $ClaudeDirectory = (Join-Path $HOME '.claude')
)

$ErrorActionPreference = 'Stop'
$skillName = 'vrchat-outfit-modelling'
$source = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "skills/$skillName")).Path
$claudeRoot = [IO.Path]::GetFullPath($ClaudeDirectory)
if ($claudeRoot -eq $source -or $claudeRoot.StartsWith(
        $source + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
    throw "The installation root must be outside the package source: $source"
}
$skillsRoot = Join-Path $claudeRoot 'skills'
$backupRoot = Join-Path $claudeRoot 'skill-backups'
$destination = Join-Path $skillsRoot $skillName

foreach ($folder in @($claudeRoot, $skillsRoot, $backupRoot, $destination)) {
    if (Test-Path -LiteralPath $folder) {
        $entry = Get-Item -Force -LiteralPath $folder
        if (-not $entry.PSIsContainer -or ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw "Expected a regular directory: $folder"
        }
    }
}
[IO.Directory]::CreateDirectory($skillsRoot) | Out-Null
[IO.Directory]::CreateDirectory($backupRoot) | Out-Null
$skillsRoot = (Resolve-Path -LiteralPath $skillsRoot).Path
$backupRoot = (Resolve-Path -LiteralPath $backupRoot).Path
$destination = Join-Path $skillsRoot $skillName
if ($source -eq $destination) {
    throw "The package source and installation are the same directory: $source"
}

$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$transaction = Join-Path $backupRoot "$skillName-$stamp-$([guid]::NewGuid().ToString('N'))"
$incoming = Join-Path $transaction 'incoming'
$previous = Join-Path $transaction $skillName
[IO.Directory]::CreateDirectory($incoming) | Out-Null

# Stage a complete copy before moving the old installation out of Claude's skill search path.
foreach ($file in Get-ChildItem -LiteralPath $source -File -Recurse) {
    $relative = $file.FullName.Substring($source.Length + 1)
    if ($relative -match '(^|[\\/])__pycache__([\\/]|$)') { continue }
    $target = Join-Path $incoming $relative
    [IO.Directory]::CreateDirectory((Split-Path -LiteralPath $target)) | Out-Null
    Copy-Item -LiteralPath $file.FullName -Destination $target
}
if (-not (Test-Path -LiteralPath (Join-Path $incoming 'SKILL.md') -PathType Leaf)) {
    throw "No SKILL.md in the staged package: $incoming"
}

if (Test-Path -LiteralPath $destination) {
    [IO.Directory]::Move($destination, $previous)
}
try {
    [IO.Directory]::Move($incoming, $destination)
}
catch {
    if ((Test-Path -LiteralPath $previous) -and -not (Test-Path -LiteralPath $destination)) {
        [IO.Directory]::Move($previous, $destination)
    }
    throw
}

Write-Output "Installed: $destination"
if (Test-Path -LiteralPath $previous) {
    Write-Output "Previous installation: $previous"
} else {
    [IO.Directory]::Delete($transaction)
}
