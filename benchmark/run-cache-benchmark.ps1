[CmdletBinding()]
param(
    [string]$BaseUrl = 'http://127.0.0.1:8085',
    [int]$ShopId = 1,
    [int]$ColdSamples = 30,
    [int]$HotSamples = 30,
    [int]$LoadThreads = 50,
    [int]$LoadLoops = 100,
    [int]$RampSeconds = 5,
    [string]$JMeterPath = 'C:\software\Apache Jmeter\apache-jmeter-5.6.3\bin\jmeter.bat',
    [string]$RedisCliPath = 'C:\software\redis\redis-cli.exe',
    [string]$OutputRoot = ''
)

$ErrorActionPreference = 'Stop'
$scriptRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$testPlan = Join-Path $scriptRoot 'cache-benchmark.jmx'

if ([string]::IsNullOrWhiteSpace($OutputRoot)) {
    $OutputRoot = Join-Path $scriptRoot 'results'
}

if (-not (Test-Path -LiteralPath $JMeterPath)) {
    throw "JMeter was not found: $JMeterPath"
}
if (-not (Test-Path -LiteralPath $RedisCliPath)) {
    throw "redis-cli was not found: $RedisCliPath"
}
if (-not (Test-Path -LiteralPath $testPlan)) {
    throw "JMeter test plan was not found: $testPlan"
}

$uri = [Uri]$BaseUrl
$port = if ($uri.IsDefaultPort) { if ($uri.Scheme -eq 'https') { 443 } else { 80 } } else { $uri.Port }
$healthUrl = "$($uri.Scheme)://$($uri.Host):$port/shop/$ShopId"

try {
    $health = Invoke-WebRequest -UseBasicParsing -Uri $healthUrl -TimeoutSec 10
    if ($health.StatusCode -ne 200 -or $health.Content -notmatch '"success"\s*:\s*true') {
        throw "Unexpected response from $healthUrl"
    }
} catch {
    throw "The HMDP service is not ready at $healthUrl. Start the service before benchmarking. $($_.Exception.Message)"
}

$null = & $RedisCliPath PING
if ($LASTEXITCODE -ne 0) {
    throw 'Redis is not reachable through redis-cli.'
}

$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$runDirectory = Join-Path $OutputRoot $stamp
$dashboardDirectory = Join-Path $runDirectory 'dashboard'
$csvPath = Join-Path $runDirectory 'raw-results.csv'
$jsonPath = Join-Path $runDirectory 'summary.json'
$markdownPath = Join-Path $runDirectory 'summary.md'
New-Item -ItemType Directory -Force -Path $runDirectory | Out-Null

$jmeterArguments = @(
    '-n',
    '-t', $testPlan,
    '-l', $csvPath,
    '-e',
    '-o', $dashboardDirectory,
    "-Jhost=$($uri.Host)",
    "-Jport=$port",
    "-JshopId=$ShopId",
    "-JcoldSamples=$ColdSamples",
    "-JhotSamples=$HotSamples",
    "-JloadThreads=$LoadThreads",
    "-JloadLoops=$LoadLoops",
    "-JrampSeconds=$RampSeconds",
    "-JredisCli=$RedisCliPath",
    '-Jjmeter.save.saveservice.print_field_names=true'
)

Write-Host "Running cache benchmark against $healthUrl"
Write-Host "Cold samples: $ColdSamples; hot samples: $HotSamples; load: $LoadThreads threads x $LoadLoops loops"
& $JMeterPath @jmeterArguments
if ($LASTEXITCODE -ne 0) {
    throw "JMeter exited with code $LASTEXITCODE. Check $runDirectory for logs and partial output."
}

$rows = Import-Csv -LiteralPath $csvPath
if (-not $rows) {
    throw "JMeter produced no samples: $csvPath"
}

function Get-Percentile {
    param([double[]]$Values, [double]$Percentile)
    if ($Values.Count -eq 0) { return 0.0 }
    $sorted = $Values | Sort-Object
    $index = [Math]::Ceiling(($Percentile / 100.0) * $sorted.Count) - 1
    $index = [Math]::Max(0, [Math]::Min($index, $sorted.Count - 1))
    return [double]$sorted[$index]
}

function Get-SampleStatistics {
    param([object[]]$Samples)
    $elapsed = [double[]]($Samples | ForEach-Object { [double]$_.elapsed })
    $successful = @($Samples | Where-Object { $_.success -eq 'true' }).Count
    $start = ($Samples | Measure-Object -Property timeStamp -Minimum).Minimum
    $end = ($Samples | ForEach-Object { [double]$_.timeStamp + [double]$_.elapsed } | Measure-Object -Maximum).Maximum
    $durationSeconds = [Math]::Max(0.001, ([double]$end - [double]$start) / 1000.0)
    [ordered]@{
        samples = $Samples.Count
        successful = $successful
        errors = $Samples.Count - $successful
        errorRatePercent = [Math]::Round((($Samples.Count - $successful) * 100.0 / $Samples.Count), 3)
        averageMs = [Math]::Round(($elapsed | Measure-Object -Average).Average, 2)
        minMs = [Math]::Round(($elapsed | Measure-Object -Minimum).Minimum, 2)
        p50Ms = [Math]::Round((Get-Percentile $elapsed 50), 2)
        p95Ms = [Math]::Round((Get-Percentile $elapsed 95), 2)
        p99Ms = [Math]::Round((Get-Percentile $elapsed 99), 2)
        maxMs = [Math]::Round(($elapsed | Measure-Object -Maximum).Maximum, 2)
        throughputRps = [Math]::Round(($Samples.Count / $durationSeconds), 2)
    }
}

$labels = @('CACHE_MISS_DB', 'CACHE_HIT_REDIS_LATENCY', 'CACHE_HIT_REDIS_LOAD')
$statistics = [ordered]@{}
foreach ($label in $labels) {
    $samples = @($rows | Where-Object { $_.label -eq $label })
    if ($samples.Count -eq 0) {
        throw "No samples found for label: $label"
    }
    $statistics[$label] = Get-SampleStatistics $samples
}

$coldAverage = [double]$statistics.CACHE_MISS_DB.averageMs
$hotAverage = [double]$statistics.CACHE_HIT_REDIS_LATENCY.averageMs
$reduction = if ($coldAverage -gt 0) {
    [Math]::Round((($coldAverage - $hotAverage) / $coldAverage) * 100.0, 2)
} else { 0.0 }

$summary = [ordered]@{
    generatedAt = (Get-Date).ToString('o')
    target = $healthUrl
    parameters = [ordered]@{
        shopId = $ShopId
        coldSamples = $ColdSamples
        hotSamples = $HotSamples
        loadThreads = $LoadThreads
        loadLoops = $LoadLoops
        rampSeconds = $RampSeconds
    }
    latencyReductionPercent = $reduction
    results = $statistics
}

$summary | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $jsonPath -Encoding utf8

$markdown = @"
# HMDP cache benchmark

- Generated: $($summary.generatedAt)
- Target: $healthUrl
- Fair latency comparison: one thread, $ColdSamples cache-miss samples versus $HotSamples cache-hit samples
- Concurrent load: $LoadThreads threads x $LoadLoops loops, ramp-up $RampSeconds seconds

| Scenario | Samples | Avg (ms) | P50 (ms) | P95 (ms) | P99 (ms) | Throughput (req/s) | Error rate |
|---|---:|---:|---:|---:|---:|---:|---:|
| Cache miss / DB | $($statistics.CACHE_MISS_DB.samples) | $($statistics.CACHE_MISS_DB.averageMs) | $($statistics.CACHE_MISS_DB.p50Ms) | $($statistics.CACHE_MISS_DB.p95Ms) | $($statistics.CACHE_MISS_DB.p99Ms) | $($statistics.CACHE_MISS_DB.throughputRps) | $($statistics.CACHE_MISS_DB.errorRatePercent)% |
| Cache hit / Redis latency | $($statistics.CACHE_HIT_REDIS_LATENCY.samples) | $($statistics.CACHE_HIT_REDIS_LATENCY.averageMs) | $($statistics.CACHE_HIT_REDIS_LATENCY.p50Ms) | $($statistics.CACHE_HIT_REDIS_LATENCY.p95Ms) | $($statistics.CACHE_HIT_REDIS_LATENCY.p99Ms) | $($statistics.CACHE_HIT_REDIS_LATENCY.throughputRps) | $($statistics.CACHE_HIT_REDIS_LATENCY.errorRatePercent)% |
| Cache hit / concurrent load | $($statistics.CACHE_HIT_REDIS_LOAD.samples) | $($statistics.CACHE_HIT_REDIS_LOAD.averageMs) | $($statistics.CACHE_HIT_REDIS_LOAD.p50Ms) | $($statistics.CACHE_HIT_REDIS_LOAD.p95Ms) | $($statistics.CACHE_HIT_REDIS_LOAD.p99Ms) | $($statistics.CACHE_HIT_REDIS_LOAD.throughputRps) | $($statistics.CACHE_HIT_REDIS_LOAD.errorRatePercent)% |

Average latency reduction (cache miss vs cache hit): **$reduction%**

The cache-miss preprocessor deletes only `hmdp-cache:shop:$ShopId` before each cold-path request. It does not flush Redis or modify database rows.
"@
$markdown | Set-Content -LiteralPath $markdownPath -Encoding utf8

Write-Host ''
Write-Host "Average latency: $coldAverage ms (miss) -> $hotAverage ms (hit), reduction $reduction%"
Write-Host "Concurrent throughput: $($statistics.CACHE_HIT_REDIS_LOAD.throughputRps) req/s; P95: $($statistics.CACHE_HIT_REDIS_LOAD.p95Ms) ms; errors: $($statistics.CACHE_HIT_REDIS_LOAD.errorRatePercent)%"
Write-Host "Summary: $markdownPath"
Write-Host "Dashboard: $(Join-Path $dashboardDirectory 'index.html')"
