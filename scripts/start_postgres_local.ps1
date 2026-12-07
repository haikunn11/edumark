$ErrorActionPreference = 'Stop'
$pgBin = 'C:\Program Files\PostgreSQL\18\bin'
$pgData = if ($env:EDUMARK_PGDATA) { $env:EDUMARK_PGDATA } else { Join-Path $env:USERPROFILE '.edumark\pgdata' }
$pgPort = if ($env:EDUMARK_PGPORT) { $env:EDUMARK_PGPORT } else { '5433' }
$pgLog = Join-Path $pgData 'postgres.log'

$listening = Get-NetTCPConnection -LocalPort ([int]$pgPort) -State Listen -ErrorAction SilentlyContinue
if ($listening) {
    Write-Host "PostgreSQL is already listening on 127.0.0.1:$pgPort."
    exit 0
}

if (!(Test-Path (Join-Path $pgData 'PG_VERSION'))) {
    throw "PostgreSQL cluster not initialized at $pgData."
}

& "$pgBin\pg_ctl.exe" -D $pgData -l $pgLog -o "-h 127.0.0.1 -p $pgPort" -w start
if ($LASTEXITCODE -ne 0) {
    throw "pg_ctl start failed with exit code $LASTEXITCODE"
}
Write-Host "PostgreSQL 18 started cleanly on 127.0.0.1:$pgPort ($pgData)."
