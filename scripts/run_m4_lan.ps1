param(
    [Parameter(Mandatory)]
    [ValidateRange(1, 2)]
    [int]$Workers,
    [ValidateRange(1, 20)]
    [int]$Repeat = 5,
    [ValidateRange(1, 65535)]
    [int]$Port = 8001,
    [string]$OutputDirectory = '.'
)

$ErrorActionPreference = 'Stop'
$base = "http://127.0.0.1:${Port}/benchmark"
$secret = Read-Host 'Host control token' -AsSecureString
$headers = @{'x-host-token' = [System.Net.NetworkCredential]::new('', $secret).Password}
$modes = @('single', 'fixed', 'adaptive')
$samples = @{}
foreach ($mode in $modes) {
    $samples[$mode] = [System.Collections.Generic.List[double]]::new()
}

try {
    $initial = Invoke-RestMethod -Uri "$base/status" -Headers $headers
    if ($initial.connected_workers -ne $Workers) {
        throw "Expected $Workers connected workers. Found $($initial.connected_workers)."
    }
    for ($round = 0; $round -lt $Repeat; $round++) {
        for ($index = 0; $index -lt $modes.Count; $index++) {
            $mode = $modes[($round + $index) % $modes.Count]
            $query = "size=1024&iterations=4096&expected_workers=$Workers&scheduling=$mode&next_run=true"
            $job = Invoke-RestMethod -Method Post -Uri "$base/start?$query" -Headers $headers
            $deadline = (Get-Date).AddMinutes(2)
            do {
                Start-Sleep -Milliseconds 250
                $state = Invoke-RestMethod -Uri "$base/status" -Headers $headers
            } while ($state.job.status -in 'queued','running' -and (Get-Date) -lt $deadline)

            $name = "m4-$Workers-$mode-$($job.job_id).json"
            $path = Join-Path $OutputDirectory $name
            $state | ConvertTo-Json -Depth 8 | Out-File -LiteralPath $path -Encoding utf8
            $expectedRemote = $Workers - 1
            $report = $state.report
            if ($state.job.status -ne 'completed' -or
                $state.job.job_id -ne $job.job_id -or
                $state.job.committed_tasks -ne 256 -or
                $report.matches_reference -ne $true -or
                $report.host_contributed -ne $true -or
                $report.remote_contributing_addresses -ne $expectedRemote -or
                $state.connected_workers -ne $Workers -or
                $report.late_contributor) {
                throw "Run failed validation. Saved $path."
            }
            $samples[$mode].Add([double]$state.elapsed_seconds)
            Write-Host ("Round {0} {1} {2:F3} s" -f ($round + 1), $mode, $state.elapsed_seconds)
        }
    }
    foreach ($mode in $modes) {
        $seconds = @($samples[$mode] | Sort-Object)
        $lower = [int][Math]::Floor(($seconds.Count - 1) / 2)
        $upper = [int][Math]::Floor($seconds.Count / 2)
        [PSCustomObject]@{
            Mode = $mode
            Samples = $seconds.Count
            MedianSeconds = ($seconds[$lower] + $seconds[$upper]) / 2
            MinSeconds = $seconds[0]
            MaxSeconds = $seconds[$seconds.Count - 1]
        }
    }
} finally {
    Remove-Variable headers,secret -ErrorAction SilentlyContinue
}
