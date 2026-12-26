# Persistent 32-bit Windows PowerShell COM Automation worker for NI Multisim.
# Speaks newline-delimited JSON over stdin/stdout so 64-bit MCP servers can
# safely drive the 32-bit MultisimInterface.MultisimApp COM object.

$ErrorActionPreference = 'Stop'
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[Console]::InputEncoding = $utf8NoBom
[Console]::OutputEncoding = $utf8NoBom

$script:App = $null
$script:Circuit = $null

function Ensure-Connected {
    if ($null -eq $script:App) {
        $script:App = New-Object -ComObject MultisimInterface.MultisimApp
    }
    if (-not $script:App.IsConnected) {
        $script:App.Connect()
    }
}

function ConvertTo-StringArray($items) {
    $list = New-Object 'System.Collections.Generic.List[string]'
    if ($null -ne $items) {
        foreach ($x in @($items)) {
            if ($null -ne $x) {
                $list.Add([string]$x)
            }
        }
    }
    return ,$list.ToArray()
}

function Send-Response($obj) {
    $json = $obj | ConvertTo-Json -Depth 10 -Compress
    [Console]::Out.WriteLine($json)
    [Console]::Out.Flush()
}

while ($true) {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line) { break }
    $line = $line.Trim()
    if ($line -eq '') { continue }

    $reqId = $null
    try {
        $req = $line | ConvertFrom-Json
        $reqId = $req.id
        $method = [string]$req.method

        switch ($method) {
            'ping' {
                Send-Response @{
                    id = $reqId
                    ok = $true
                    result = @{
                        pong = $true
                        bits = [IntPtr]::Size * 8
                        pid = $PID
                    }
                }
            }
            'status' {
                Ensure-Connected
                Send-Response @{
                    id = $reqId
                    ok = $true
                    result = @{
                        connected = [bool]$script:App.IsConnected
                        version = [string]$script:App.VersionInfo
                        path = [string]$script:App.Path
                        worker_bits = [IntPtr]::Size * 8
                        worker_pid = $PID
                    }
                }
            }
            'run_command_file' {
                Ensure-Connected
                $cmdPath = [string]$req.params.command_file
                $logPath = [string]$req.params.log_file
                if (-not (Test-Path -LiteralPath $cmdPath)) {
                    throw "Command file not found: $cmdPath"
                }
                $timeoutSec = 120.0
                if ($null -ne $req.params.timeout) {
                    $timeoutSec = [double]$req.params.timeout
                }

                if ($null -eq $script:Circuit) {
                    $script:Circuit = $script:App.NewFile()
                }
                $t0 = Get-Date
                $null = $script:Circuit.DoCommandLine($cmdPath, $logPath)
                $state = [int]$script:Circuit.SimulationState
                while ($state -ne 0 -and ((Get-Date) - $t0).TotalSeconds -lt $timeoutSec) {
                    Start-Sleep -Milliseconds 150
                    $state = [int]$script:Circuit.SimulationState
                }
                $timedOut = ($state -ne 0)
                if ($timedOut) {
                    try { $script:Circuit.StopSimulation() } catch {}
                    $state = [int]$script:Circuit.SimulationState
                }
                $elapsed = [Math]::Round(((Get-Date) - $t0).TotalSeconds, 3)
                $lastErr = ''
                try { $lastErr = [string]$script:Circuit.LastErrorMessage } catch {}
                Send-Response @{
                    id = $reqId
                    ok = $true
                    result = @{
                        state = $state
                        timed_out = $timedOut
                        elapsed_seconds = $elapsed
                        last_error = $lastErr
                        log_exists = (Test-Path -LiteralPath $logPath)
                    }
                }
            }
            'open_circuit' {
                Ensure-Connected
                $path = [string]$req.params.path
                if (-not (Test-Path -LiteralPath $path)) {
                    throw "Circuit file not found: $path"
                }
                $script:Circuit = $script:App.OpenFile($path)
                $comps = @()
                $outs = @()
                try { $comps = ConvertTo-StringArray ($script:Circuit.EnumComponents(0)) } catch {}
                try { $outs = ConvertTo-StringArray ($script:Circuit.EnumOutputs(0)) } catch {}
                Send-Response @{
                    id = $reqId
                    ok = $true
                    result = @{
                        name = [string]$script:Circuit.CircuitName
                        file = [string]$script:Circuit.FileName
                        state = [int]$script:Circuit.SimulationState
                        components = $comps
                        outputs = $outs
                    }
                }
            }
            'list_components' {
                if ($null -eq $script:Circuit) {
                    throw 'No circuit is currently open. Call open_circuit first.'
                }
                $comps = @()
                $outs = @()
                try { $comps = ConvertTo-StringArray ($script:Circuit.EnumComponents(0)) } catch {}
                try { $outs = ConvertTo-StringArray ($script:Circuit.EnumOutputs(0)) } catch {}
                Send-Response @{
                    id = $reqId
                    ok = $true
                    result = @{
                        name = [string]$script:Circuit.CircuitName
                        file = [string]$script:Circuit.FileName
                        state = [int]$script:Circuit.SimulationState
                        components = $comps
                        outputs = $outs
                    }
                }
            }
            'get_circuit_image' {
                if ($null -eq $script:Circuit) {
                    throw 'No circuit is currently open. Call open_circuit first.'
                }
                $outPath = [string]$req.params.path
                $fmt = 0
                if ($null -ne $req.params.format) {
                    $fmt = [int]$req.params.format
                }
                $saved = [string]$script:Circuit.GetCircuitImage($fmt, $outPath)
                Send-Response @{
                    id = $reqId
                    ok = $true
                    result = @{
                        path = $saved
                        exists = (Test-Path -LiteralPath $outPath)
                    }
                }
            }
            'set_rlc_value' {
                if ($null -eq $script:Circuit) {
                    throw 'No circuit is currently open. Call open_circuit first.'
                }
                $comp = [string]$req.params.component
                $val = [double]$req.params.value
                $null = $script:Circuit.GetType().InvokeMember(
                    'RLCValue',
                    [System.Reflection.BindingFlags]::SetProperty,
                    $null,
                    $script:Circuit,
                    @($comp, $val)
                )
                $readback = [double]$script:Circuit.GetType().InvokeMember(
                    'RLCValue',
                    [System.Reflection.BindingFlags]::GetProperty,
                    $null,
                    $script:Circuit,
                    @($comp)
                )
                Send-Response @{
                    id = $reqId
                    ok = $true
                    result = @{
                        component = $comp
                        value = $readback
                    }
                }
            }
            'disconnect' {
                if ($null -ne $script:App) {
                    try { $script:App.Disconnect() } catch {}
                    $script:App = $null
                    $script:Circuit = $null
                }
                Send-Response @{
                    id = $reqId
                    ok = $true
                    result = @{ connected = $false }
                }
            }
            'shutdown' {
                if ($null -ne $script:App) {
                    try { $script:App.Disconnect() } catch {}
                    $script:App = $null
                    $script:Circuit = $null
                }
                Send-Response @{
                    id = $reqId
                    ok = $true
                    result = @{ bye = $true }
                }
                break
            }
            default {
                Send-Response @{
                    id = $reqId
                    ok = $false
                    error = "Unknown worker method: $method"
                }
            }
        }
    }
    catch {
        Send-Response @{
            id = $reqId
            ok = $false
            error = $_.Exception.Message
        }
    }
}
