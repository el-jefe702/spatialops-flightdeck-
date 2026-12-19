#Requires -Version 5.1
[CmdletBinding()]
param(
    [string]$RootDir     = (Get-Location).Path,
    [string]$KokoroUrl   = "http://127.0.0.1:8880/v1/audio/speech",
    [string]$KokoroVoice = "bm_george",
    [double]$KokoroSpeed = 1.00,
    [double]$TailBuffer  = 1.0
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

foreach ($tool in @("ffmpeg", "ffprobe")) {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) {
        throw "Missing '$tool' in PATH. Install FFmpeg and retry."
    }
}

$AudioDir = Join-Path $RootDir "assets\audio"
New-Item -ItemType Directory -Force -Path $AudioDir | Out-Null

$Vo60File  = Join-Path $AudioDir "vo_60s.wav"
$Vo30File  = Join-Path $AudioDir "vo_30s.wav"
$Bed60File = Join-Path $AudioDir "bed_60s.wav"

$Script60 = @"
Running multiple brands and client builds out of scattered folders and spreadsheets? It's slow  and it leaks.
Spatial Ops Flight Deck is a self-hosted operations cockpit that runs every job through a strict six-stage pipeline  from intake to paid.
Stage zero logs the job and isolates client data. Stage one locks discovery specs before you spend a dime. Stage two prices your B.O.M., generates parametric CAD, and compiles executive PDFs automatically.
Each brand renders in its own skin  heritage gold for SLCreations, woodcut for Defiant Fungi, or clean white-label invoices for partner I.T. with zero parent marks.
Stage three builds quotes and final invoices. Stage five bundles delivery zips. Meanwhile, a two-tier Qdrant firewall locks private client vaults and only feeds scrubbed knowledge to your internal brain.
Local SQLite, local Ollama models, local Typst compiler. Zero SaaS tax. Ninety-five smoke checks green.
One cockpit. Four brands. Total control. Spatial Ops Flight Deck  built to ship.
"@

$Script30 = @"
Running multiple brands out of spreadsheets? It's slow  and it leaks.
Spatial Ops Flight Deck runs every job through one local pipeline: log intake, lock discovery specs, price your B.O.M., generate CAD, and compile branded PDFs and invoices automatically.
SLCreations, Defiant Fungi, or white-label partner I.T.  all behind a two-tier Qdrant firewall that keeps client data isolated.
Local Ollama, local Typst, zero SaaS tax, ninety-five checks green.
One cockpit. Total control. Spatial Ops Flight Deck  built to ship.
"@

function Get-AtempoFilter([double]$Factor) {
    $parts = @()
    $rem = $Factor
    while ($rem -gt 2.0) {
        $parts += "atempo=2.0"
        $rem = $rem / 2.0
    }
    $fmt = [string]::Format([System.Globalization.CultureInfo]::InvariantCulture, "{0:F4}", $rem)
    $parts += "atempo=${fmt}"
    return ($parts -join ",")
}

function New-VoiceoverTrack {
    param([string]$Text, [string]$OutWav, [double]$TargetSeconds)

    $tmpRaw = [System.IO.Path]::ChangeExtension($OutWav, ".raw.wav")
    $usedKokoro = $false

    try {
        $payload = @{
            model           = "kokoro"
            input           = $Text
            voice           = $KokoroVoice
            response_format = "wav"
            speed           = $KokoroSpeed
        } | ConvertTo-Json -Depth 4

        Invoke-RestMethod -Uri $KokoroUrl -Method Post -ContentType "application/json" `
            -Body $payload -OutFile $tmpRaw -TimeoutSec 25 | Out-Null

        if ((Test-Path $tmpRaw) -and ((Get-Item $tmpRaw).Length -gt 4096)) {
            $usedKokoro = $true
            Write-Host "  [TTS] Kokoro ($KokoroVoice @ ${KokoroSpeed}x) -> $(Split-Path $OutWav -Leaf)" -ForegroundColor Green
        }
    } catch {
        Write-Host "  [TTS] Kokoro unreachable at $KokoroUrl; falling back to Windows SAPI..." -ForegroundColor Yellow
    }

    if (-not $usedKokoro) {
        Add-Type -AssemblyName System.Speech
        $synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
        $synth.Rate = 0
        $synth.SetOutputToWaveFile($tmpRaw)
        $synth.Speak($Text)
        $synth.Dispose()
        Write-Host "  [TTS] Windows SAPI -> $(Split-Path $OutWav -Leaf)" -ForegroundColor Yellow
    }

    $rawDurStr = (& ffprobe -v error -show_entries format=duration -of default=noprint_wrappers=1:nokey=1 $tmpRaw).Trim()
    $rawDur    = [double]::Parse($rawDurStr, [System.Globalization.CultureInfo]::InvariantCulture)
    $fitLimit  = $TargetSeconds - $TailBuffer

    $filters = @()
    if ($rawDur -gt $fitLimit) {
        $tempo = $rawDur / $fitLimit
        $filters += (Get-AtempoFilter -Factor $tempo)
        Write-Host ("        Auto-fit: raw {0:F2}s -> {1:F2}s (atempo={2:F3}x)" -f $rawDur, $fitLimit, $tempo) -ForegroundColor DarkCyan
    } else {
        Write-Host ("        Auto-fit: raw {0:F2}s fits cleanly inside {1:F2}s" -f $rawDur, $fitLimit) -ForegroundColor DarkCyan
    }

    $filters += "aresample=48000"
    $filters += "aformat=channel_layouts=stereo"
    $filters += "loudnorm=I=-16:TP=-1.5:LRA=11"
    $filters += "apad=whole_dur=${TargetSeconds}"
    $afChain = $filters -join ","

    & ffmpeg -y -loglevel error -i $tmpRaw -af $afChain -t $TargetSeconds -c:a pcm_s16le $OutWav
    Remove-Item -Force $tmpRaw -ErrorAction SilentlyContinue
}

Write-Host "`n[1/3] Generating voiceover tracks..." -ForegroundColor Cyan
New-VoiceoverTrack -Text $Script60 -OutWav $Vo60File -TargetSeconds 60.0
New-VoiceoverTrack -Text $Script30 -OutWav $Vo30File -TargetSeconds 30.0

Write-Host "`n[2/3] Synthesizing 60s minimal dark-synth industrial bed..." -ForegroundColor Cyan
$bedExpr = "0.40*sin(2*PI*55*t)*(0.6+0.4*sin(2*PI*1.5333*t))+0.18*sin(2*PI*110*t)*exp(-5*mod(t,0.6522))+0.06*sin(2*PI*165*t)*exp(-9*mod(t,0.3261))"
& ffmpeg -y -loglevel error `
    -f lavfi -i "aevalsrc='${bedExpr}':s=48000:d=60" `
    -af "lowpass=f=240,acompressor=threshold=-18dB:ratio=3:attack=10:release=120,afade=t=in:st=0:d=1.2,afade=t=out:st=58.5:d=1.5,aformat=channel_layouts=stereo" `
    -c:a pcm_s16le $Bed60File

Write-Host "`n[3/3] Verifying audio assets..." -ForegroundColor Cyan
foreach ($f in @($Vo60File, $Vo30File, $Bed60File)) {
    if (Test-Path $f) {
        $mb  = [Math]::Round((Get-Item $f).Length / 1MB, 2)
        $dur = (& ffprobe -v error -show_entries format=duration -of default=noprint_wrappers=1:nokey=1 $f).Trim()
        Write-Host ("  PASS: {0} ({1} MB, {2}s)" -f (Split-Path $f -Leaf), $mb, [Math]::Round([double]$dur, 2)) -ForegroundColor Green
    } else {
        Write-Host ("  FAIL: Missing {0}" -f $f) -ForegroundColor Red
    }
}
