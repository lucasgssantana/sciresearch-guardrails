<#
.SYNOPSIS
    Portable Windows HPC CPU queue wrapper using a Named Mutex and BelowNormal priority.
.DESCRIPTION
    Serializes heavy Python or R statistical/ML workloads across concurrent agent terminals
    and prevents BLAS/OpenMP thread oversubscription while keeping the system responsive.
#>

param(
    [Alias("script")]
    [Parameter(Mandatory = $true)]
    [string]$Script,
    [Alias("timeout-fila")]
    [int]$QueueTimeoutSeconds = 1800,
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$ForwardArgs
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)

$ResolvedScript = (Resolve-Path $Script).Path
$LogicalCores = [Environment]::ProcessorCount
$BudgetThreads = [Math]::Max(1, $LogicalCores - 2)

$env:OMP_NUM_THREADS = "1"
$env:MKL_NUM_THREADS = "1"
$env:OPENBLAS_NUM_THREADS = "1"
$env:VECLIB_MAXIMUM_THREADS = "1"
$env:NUMEXPR_NUM_THREADS = "1"
$env:LOKY_MAX_CPU_COUNT = [string]$BudgetThreads
$env:POLARS_MAX_THREADS = [string]$BudgetThreads
$env:PYTHONIOENCODING = "utf-8"

$PythonBin = if ($env:SCIRESEARCH_PYTHON) { $env:SCIRESEARCH_PYTHON } else { "python" }
$RscriptBin = if ($env:SCIRESEARCH_RSCRIPT) { $env:SCIRESEARCH_RSCRIPT } else { "Rscript" }
$Ext = [System.IO.Path]::GetExtension($ResolvedScript).ToLowerInvariant()

$Mutex = [System.Threading.Mutex]::new($false, "Local\SciResearch_HPC_CPU_Lock")
$HasHandle = $false
$ExitCode = 0

try {
    try {
        $HasHandle = $Mutex.WaitOne(0)
        if (-not $HasHandle) {
            Write-Host "[HPC Queue] Waiting for global CPU lock (max ${QueueTimeoutSeconds}s)..." -ForegroundColor Yellow
            $HasHandle = $Mutex.WaitOne([TimeSpan]::FromSeconds($QueueTimeoutSeconds))
        }
    } catch [System.Threading.AbandonedMutexException] {
        $HasHandle = $true
        Write-Host "[HPC Queue] Recovered abandoned mutex from prior process." -ForegroundColor DarkYellow
    }

    if (-not $HasHandle) {
        Write-Error "[HPC Queue] Timed out after ${QueueTimeoutSeconds}s waiting for CPU lock."
        exit 124
    }

    $psi = [System.Diagnostics.ProcessStartInfo]::new()
    if ($Ext -eq ".r") {
        $psi.FileName = $RscriptBin
        $psi.ArgumentList.Add("--vanilla")
    } else {
        $psi.FileName = $PythonBin
    }
    $psi.ArgumentList.Add($ResolvedScript)
    foreach ($arg in $ForwardArgs) {
        $psi.ArgumentList.Add($arg)
    }
    $psi.UseShellExecute = $false

    $proc = [System.Diagnostics.Process]::Start($psi)
    try {
        $proc.PriorityClass = [System.Diagnostics.ProcessPriorityClass]::BelowNormal
    } catch {
        Write-Host "[HPC Queue] Unable to adjust PriorityClass; continuing normally."
    }
    $proc.WaitForExit()
    $ExitCode = $proc.ExitCode
} finally {
    if ($HasHandle) {
        $Mutex.ReleaseMutex()
    }
    $Mutex.Dispose()
}

exit $ExitCode
