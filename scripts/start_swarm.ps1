param([string]$Database = 'swarm.sqlite3', [int]$Port = 8001, [switch]$NoBrowser)

$previous = $env:SWARM_DB
Push-Location (Split-Path -Parent $PSScriptRoot)
try {
    $env:SWARM_DB = $Database
    $launchOptions = @('--port', $Port)
    if ($NoBrowser) { $launchOptions += '--no-browser' }
    & .\.venv\Scripts\python.exe -m benchmarks.launch @launchOptions
    if ($LASTEXITCODE -ne 0) { throw "Coordinator stopped with exit code $LASTEXITCODE." }
} finally {
    $env:SWARM_DB = $previous
    Pop-Location
}
