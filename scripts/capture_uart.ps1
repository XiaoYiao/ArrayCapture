# Connect only verified common ground and board TX to a compatible, isolated
# receiver. Leave VCC, adapter TX, DTR and RTS physically disconnected.
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][ValidatePattern('^COM[0-9]+$')][string]$Port,
    [Parameter(Mandatory=$true)][string]$OutputFile,
    [ValidateRange(1200,1000000)][int]$Baud=115200
)
$ErrorActionPreference='Stop'
$serial=[IO.Ports.SerialPort]::new($Port,$Baud,[IO.Ports.Parity]::None,8,[IO.Ports.StopBits]::One)
$serial.DtrEnable=$false
$serial.RtsEnable=$false
$serial.Handshake=[IO.Ports.Handshake]::None
$serial.ReadTimeout=500
$stream=$null
$writer=$null
try {
    $dest=$ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputFile)
    $stream=[IO.File]::Open($dest,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::Read)
    $writer=[IO.StreamWriter]::new($stream,[Text.UTF8Encoding]::new($false))
    $writer.AutoFlush=$true
    $serial.Open()
    Write-Host "Listening on $Port at $Baud. Ctrl+C stops logging."
    $buf=[byte[]]::new(4096)
    while ($true) {
        try { $n=$serial.Read($buf,0,$buf.Length) }
        catch [TimeoutException] { continue }
        if ($n -gt 0) {
            $entry=[ordered]@{
                utc=[DateTime]::UtcNow.ToString('o')
                text=[Text.Encoding]::UTF8.GetString($buf,0,$n)
                raw=[Convert]::ToBase64String($buf,0,$n)
            }
            $writer.WriteLine(($entry | ConvertTo-Json -Compress))
        }
    }
} finally {
    $serial.Dispose()
    if ($writer) { $writer.Dispose() }
    if ($stream) { $stream.Dispose() }
}
