param([switch]$Desktop)

$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
$pythonw = Join-Path $repoRoot '.venv\Scripts\pythonw.exe'
if (-not (Test-Path -LiteralPath $pythonw -PathType Leaf)) {
    throw 'Set up the Voices .venv and install requirements.txt before creating a shortcut.'
}

$folders = @([Environment]::GetFolderPath('Programs'))
if ($Desktop) {
    $folders += [Environment]::GetFolderPath('DesktopDirectory')
}

$icon = @('Voices.ico', 'templates\voices.ico') |
    ForEach-Object { Join-Path $repoRoot $_ } |
    Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } |
    Select-Object -First 1

$shell = New-Object -ComObject WScript.Shell
foreach ($folder in $folders) {
    $path = Join-Path $folder 'Voices.lnk'
    $shortcut = $shell.CreateShortcut($path)
    $shortcut.TargetPath = $pythonw
    $shortcut.Arguments = 'desktop.py'
    $shortcut.WorkingDirectory = $repoRoot
    $shortcut.Description = 'Voices desktop app'
    if ($icon) { $shortcut.IconLocation = "$icon,0" }
    $shortcut.Save()
    Write-Output "Created $path"
}
