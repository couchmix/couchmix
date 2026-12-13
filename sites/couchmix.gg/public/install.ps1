#Requires -Version 5.1
# Run the installer published with the latest stable release.
& {
    $ErrorActionPreference = 'Stop'
    $url = 'https://github.com/couchmix/couchmix/releases/latest/download/install.ps1'
    $dir = Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString('N'))
    $null = New-Item -ItemType Directory -Path $dir
    try {
        $installer = Join-Path $dir 'install.ps1'
        Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $installer
        & $installer
    } finally {
        Remove-Item -LiteralPath $dir -Recurse -Force
    }
}
