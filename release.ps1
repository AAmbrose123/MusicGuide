# Put Music Guide on GitHub and publish a new version.
# GitHub then builds MusicGuide.exe, the phone app (MusicGuide.apk) and MusicGuide-Server.zip for fractal.
$ErrorActionPreference = "Continue"
Set-Location $PSScriptRoot
$Owner = "AAmbrose123"
$Name = "MusicGuide"
$Repo = "https://github.com/$Owner/$Name.git"
$HasGh = [bool](Get-Command gh -ErrorAction SilentlyContinue)

function Fail($msg) {
    Write-Host ""
    Write-Host $msg -ForegroundColor Red
    Read-Host "Press Enter to close"
    exit 1
}
function Run {
    & git @args
    if ($LASTEXITCODE -ne 0) { Fail "This step failed:  git $($args -join ' ')" }
}

if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    Fail "Git is not installed. Get it from https://git-scm.com/download/win"
}

# First run: make the GitHub repository if it isn't there yet
git ls-remote $Repo *> $null
if ($LASTEXITCODE -ne 0) {
    if ($HasGh) {
        Write-Host "Making the $Name repository on GitHub..."
        gh repo create "$Owner/$Name" --public --description "Music Guide: albums, artist photos, lyrics, playlists - plus a phone app" | Out-Null
    }
    git ls-remote $Repo *> $null
    if ($LASTEXITCODE -ne 0) {
        Write-Host ""
        Write-Host "GitHub needs an empty repository called $Name first." -ForegroundColor Yellow
        Write-Host "A page is opening: keep the name $Name, leave everything else empty, and click 'Create repository'."
        Start-Process "https://github.com/new?name=$Name&description=Music+Guide"
        Read-Host "Press Enter here once it's made"
        git ls-remote $Repo *> $null
        if ($LASTEXITCODE -ne 0) { Fail "Still can't see $Repo - check the name and that you're signed in to GitHub as $Owner." }
    }
}

# Link this folder to the repository (your files are kept as they are)
if (-not (Test-Path ".git")) {
    Write-Host "Linking this folder to $Repo ..."
    Run init -q -b main
    Run remote add origin $Repo
}
if (-not (git remote)) { Run remote add origin $Repo }
if (-not (git config user.name))  { Run config user.name $Owner }
if (-not (git config user.email)) { Run config user.email "$Owner@users.noreply.github.com" }
git fetch -q origin 2>$null
$remoteMain = git rev-parse -q --verify origin/main 2>$null
if (-not (git rev-parse -q --verify HEAD 2>$null) -and $remoteMain) { Run reset -q origin/main }
git branch -M main 2>$null
if ($remoteMain) {
    git merge-base --is-ancestor HEAD origin/main 2>$null
    if ($LASTEXITCODE -eq 0) { Run reset -q origin/main }
    else { Run pull -q --rebase --autostash origin main }
}

# Put the GitHub build workflow in place (it ships as release-workflow.yml)
if (Test-Path "release-workflow.yml") {
    New-Item -ItemType Directory -Force ".github\workflows" | Out-Null
    Move-Item -Force "release-workflow.yml" ".github\workflows\release.yml"
}

# The phone app's signing key goes to GitHub as a secret (never into the repository)
$jks = Join-Path $PSScriptRoot "android\music-guide.jks"
if ((Test-Path $jks) -and -not (Test-Path ".git\mg-signing-done")) {
    if ($HasGh) {
        Write-Host "Giving GitHub the phone app's signing key (as a private secret)..."
        [Convert]::ToBase64String([IO.File]::ReadAllBytes($jks)) | gh secret set MG_KEYSTORE_B64 --repo "$Owner/$Name"
        "musicguide" | gh secret set MG_KS_PASS --repo "$Owner/$Name"
        if ($LASTEXITCODE -eq 0) { New-Item ".git\mg-signing-done" -ItemType File | Out-Null }
    } else {
        & "$PSScriptRoot\Set up phone app signing.bat"
        New-Item ".git\mg-signing-done" -ItemType File | Out-Null
    }
}

$py = Join-Path $PSScriptRoot "music_guide.py"
$utf8 = New-Object System.Text.UTF8Encoding $false
$src = [IO.File]::ReadAllText($py, $utf8)
$cur = if ($src -cmatch '(?m)^VERSION = "([^"]*)"') { $Matches[1] } else { "?" }

Write-Host ""
Write-Host "Current version: $cur" -ForegroundColor Cyan
$ver = (Read-Host "New version number (press Enter for $cur)").Trim().TrimStart("v", "V")
if (-not $ver) { $ver = $cur }
if ($ver -notmatch '^\d+(\.\d+){1,3}$') { Fail "'$ver' isn't a version number like 2.0.1" }
if (git tag -l "v$ver") { Fail "v$ver was already released - pick a higher number." }
$msg = (Read-Host "What changed? (one line)").Trim()
if (-not $msg) { $msg = "Version $ver" }

$src = ([regex]'(?m)^VERSION = "[^"]*"').Replace($src, "VERSION = `"$ver`"", 1)
[IO.File]::WriteAllText($py, $src, $utf8)

Run add -A
git diff --cached --quiet
if ($LASTEXITCODE -ne 0) { Run commit -q -m "v${ver}: $msg" }
Run tag -a "v$ver" -m $msg
git branch -M main 2>$null
Write-Host "Uploading to GitHub (a sign-in window may pop up the first time)..."
Run push -q -u origin main
Run push -q origin "v$ver"

Write-Host ""
Write-Host "Done! GitHub is building v$ver now (about 5 minutes)." -ForegroundColor Green
Write-Host "The downloads will appear at https://github.com/$Owner/$Name/releases"
Start-Process "https://github.com/$Owner/$Name/actions"
Read-Host "Press Enter to close"
