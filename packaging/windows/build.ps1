<#
.SYNOPSIS
  Build the stand-alone MenuForge programs with PyInstaller.

.DESCRIPTION
  Nothing here is needed to run MenuForge from source. PyInstaller is fetched by uv
  for this one command and is not added to the project's dependencies. The licence of
  Python itself is downloaded once per Python version.

  Output goes to packaging\windows\dist:
    default      dist\menuforge\            a folder: menuforge.exe, menuforgew.exe, _internal\
    -OneFile     dist\menuforge.exe         two self-extracting programs (slower to start)
                 dist\menuforgew.exe

.PARAMETER OneFile
  Build single-file programs instead of a folder.

.PARAMETER Lean
  Leave Pillow and cryptography out. convert-image, encrypt and decrypt then stop
  with a message naming the missing package; everything else works.

.PARAMETER Small
  -Lean, and also without OpenSSL: smallest, but checksum and dedupe hash more slowly.

.PARAMETER SkipSmokeTest
  Do not run smoke.py against the result.
#>
param(
    [switch]$OneFile,
    [switch]$Lean,
    [switch]$Small,
    [switch]$SkipSmokeTest
)

$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot
$root = (Resolve-Path (Join-Path $here '..\..')).Path

$env:MENUFORGE_ONEFILE = if ($OneFile) { '1' } else { '' }
if ($Small) { $Lean = $true }
$env:MENUFORGE_LEAN = if ($Lean) { '1' } else { '' }
$env:MENUFORGE_SMALL = if ($Small) { '1' } else { '' }

# PyInstaller logs to stderr. Windows PowerShell 5.1 turns redirected stderr of a
# native program into errors, so from here on failures are detected by exit code.
$ErrorActionPreference = 'Continue'

# --no-dev keeps test tools out of the build environment; the spec's exclude list
# is what actually guarantees they are not bundled.
$uv = @('run', '--project', $root, '--no-dev', '--with', 'pyinstaller>=6.10')
if (-not $Lean) { $uv += @('--extra', 'all') }

# Python's licence has to travel with the programs, and uv's Python comes without the text.
$python = (& uv @uv python -c 'import platform; print(platform.python_version())') | Select-Object -Last 1
if ($LASTEXITCODE -ne 0) { throw 'uv could not start Python.' }
$licenses = Join-Path $here 'build\licenses'
New-Item -ItemType Directory -Force $licenses | Out-Null
foreach ($item in @(@('LICENSE', 'LICENSE.txt'), @('Doc/license.rst', 'INCORPORATED-SOFTWARE.rst'))) {
    $target = Join-Path $licenses "Python-$python-$($item[1])"
    if (-not (Test-Path $target)) {
        $source = "https://raw.githubusercontent.com/python/cpython/v$python/$($item[0])"
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        try { Invoke-WebRequest -UseBasicParsing $source -OutFile "$target.partial" -ErrorAction Stop }
        catch { throw "Could not fetch Python's licence from ${source}: $_" }
        Move-Item "$target.partial" $target
    }
}

& uv @uv pyinstaller (Join-Path $here 'menuforge.spec') `
    --noconfirm --clean `
    --distpath (Join-Path $here 'dist') `
    --workpath (Join-Path $here $(if ($OneFile) { 'build\onefile' } else { 'build\folder' }))
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed with exit code $LASTEXITCODE" }

$exe = if ($OneFile) { Join-Path $here 'dist\menuforge.exe' } else { Join-Path $here 'dist\menuforge\menuforge.exe' }
if (-not $SkipSmokeTest) {
    $smoke = @((Join-Path $here 'smoke.py'), $exe)
    if (-not $Lean) { $smoke += '--extras' }
    & uv run --project $root --no-dev python @smoke
    if ($LASTEXITCODE -ne 0) { throw 'The built program failed the smoke test.' }
}

# Name the two programs: dist\ may hold a folder build as well, and -Recurse on a
# file path would also find the programs of the same name inside it.
$files = if ($OneFile) { Get-Item $exe, (Join-Path $here 'dist\menuforgew.exe') } else { Get-ChildItem (Join-Path $here 'dist\menuforge') -Recurse -File }
$size = ($files | Measure-Object Length -Sum).Sum
'{0}: {1} file(s), {2:N1} MB' -f (Split-Path $exe), @($files).Count, ($size / 1MB)
