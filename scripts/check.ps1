$ErrorActionPreference = 'Stop'
Push-Location (Join-Path $PSScriptRoot '..')
$oldDb = $env:EXAM_FINDING_DATABASE_URL
$oldRaw = $env:EXAM_FINDING_RAW_DATA_PATH
try {
    $python = Join-Path $PWD '.venv\Scripts\python.exe'
    if (!(Test-Path -LiteralPath $python)) { throw 'Run uv sync --locked first.' }
    $scratch = Join-Path $env:TEMP ('exam-check-' + [guid]::NewGuid())
    $env:EXAM_FINDING_DATABASE_URL = "sqlite:///$scratch/check.db"
    $env:EXAM_FINDING_RAW_DATA_PATH = "$scratch/raw"
    & $python -m app.cli init-db
    if ($LASTEXITCODE) { throw 'Database migration failed.' }
    & $python -m alembic check
    if ($LASTEXITCODE) { throw 'Schema check failed.' }
    & $python -m pytest -ra
    if ($LASTEXITCODE) { throw 'Tests failed.' }
} finally {
    $env:EXAM_FINDING_DATABASE_URL = $oldDb
    $env:EXAM_FINDING_RAW_DATA_PATH = $oldRaw
    Pop-Location
}
