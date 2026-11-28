#Requires -Version 5.1
<#
.SYNOPSIS
  GitHub-Release anstoßen: VERSION bump → Commit → Tag vX.Y.Z → Push.
  GitHub Actions (.github/workflows/release.yml) baut danach das tar.gz.

.EXAMPLE
  .\install\release.ps1
  # Patch-Bump (1.1.2 → 1.1.3), commit, tag, push

.EXAMPLE
  .\install\release.ps1 -Bump minor

.EXAMPLE
  .\install\release.ps1 -Version 1.2.0

.EXAMPLE
  .\install\release.ps1 -TagOnly
  # Nur Tag für aktuelle VERSION (wenn VERSION schon committed ist)

.EXAMPLE
  .\install\release.ps1 -DryRun
#>
[CmdletBinding()]
param(
    [ValidateSet("patch", "minor", "major")]
    [string] $Bump = "patch",

    [string] $Version,

    [switch] $TagOnly,

    [switch] $DryRun,

    [switch] $NoPush
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$Root = Resolve-Path (Join-Path $PSScriptRoot "..")
Set-Location $Root

function Get-VersionFile {
    $p = Join-Path $Root "VERSION"
    if (-not (Test-Path $p)) { throw "VERSION fehlt: $p" }
    return (Get-Content -Raw $p).Trim()
}

function Set-VersionFile([string] $v) {
    Set-Content -Path (Join-Path $Root "VERSION") -Value "$v`n" -NoNewline -Encoding utf8
}

function Bump-SemVer([string] $cur, [string] $kind) {
    if ($cur -notmatch '^(\d+)\.(\d+)\.(\d+)$') {
        throw "VERSION '$cur' ist kein SemVer X.Y.Z"
    }
    $maj = [int]$Matches[1]; $min = [int]$Matches[2]; $pat = [int]$Matches[3]
    switch ($kind) {
        "major" { $maj++; $min = 0; $pat = 0 }
        "minor" { $min++; $pat = 0 }
        default { $pat++ }
    }
    return "$maj.$min.$pat"
}

function Assert-SemVer([string] $v) {
    if ($v -notmatch '^\d+\.\d+\.\d+$') {
        throw "Version muss X.Y.Z sein, got: $v"
    }
}

function Invoke-Git([string[]] $GitArgs) {
    Write-Host "> git $($GitArgs -join ' ')" -ForegroundColor DarkGray
    if ($DryRun) { return }
    & git @GitArgs
    if ($LASTEXITCODE -ne 0) {
        throw "git $($GitArgs[0]) fehlgeschlagen (Exit $LASTEXITCODE)"
    }
}

# --- Vorchecks ---
$status = git status --porcelain
if ($status) {
    Write-Host "Arbeitsbaum nicht sauber:" -ForegroundColor Yellow
    Write-Host $status
    throw "Bitte zuerst committen oder stashen (oder nur -TagOnly auf sauberem Tree)."
}

$branch = (git rev-parse --abbrev-ref HEAD).Trim()
if ($branch -ne "main" -and $branch -ne "master") {
    Write-Host "Warnung: Branch ist '$branch' (nicht main/master)." -ForegroundColor Yellow
}

$cur = Get-VersionFile
Assert-SemVer $cur

if ($TagOnly) {
    $new = $cur
} elseif ($Version) {
    Assert-SemVer $Version
    $new = $Version
} else {
    $new = Bump-SemVer $cur $Bump
}

$tag = "v$new"
Write-Host "Release: $cur → $new  (Tag $tag)" -ForegroundColor Cyan

$existing = git tag -l $tag
if ($existing) {
    throw "Tag $tag existiert bereits. Anderen -Version/-Bump wählen oder Tag löschen."
}

# Remote-Tag prüfen (optional)
$remoteTags = git ls-remote --tags origin "refs/tags/$tag" 2>$null
if ($remoteTags) {
    throw "Tag $tag existiert bereits auf origin."
}

if (-not $TagOnly -and $new -ne $cur) {
    Write-Host "VERSION → $new"
    if (-not $DryRun) { Set-VersionFile $new }
    Invoke-Git @("add", "VERSION")
    $msg = "Release $new"
    # HEREDOC-ähnlich ohne bash: -m reicht für eine Zeile
    Invoke-Git @("commit", "-m", $msg)
} elseif (-not $TagOnly -and $new -eq $cur) {
    Write-Host "VERSION ist schon $new – kein VERSION-Commit." -ForegroundColor DarkGray
}

# Tag auf HEAD
Invoke-Git @("tag", "-a", $tag, "-m", "Release $new")

if ($NoPush) {
    Write-Host "Kein Push (-NoPush). Lokal: Tag $tag. Push später mit:" -ForegroundColor Yellow
    Write-Host "  git push origin HEAD"
    Write-Host "  git push origin $tag"
    exit 0
}

Invoke-Git @("push", "origin", "HEAD")
Invoke-Git @("push", "origin", $tag)

Write-Host ""
Write-Host "Tag $tag gepusht. Actions baut das Release:" -ForegroundColor Green
Write-Host "  https://github.com/DK8DE/websdr/actions"
Write-Host "  https://github.com/DK8DE/websdr/releases"

if (Get-Command gh -ErrorAction SilentlyContinue) {
    Write-Host ""
    Write-Host "Laufende Workflows (gh):" -ForegroundColor DarkGray
    if (-not $DryRun) {
        gh run list --workflow=release.yml --limit 3 2>$null
    }
}
