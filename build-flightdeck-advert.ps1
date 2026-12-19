#Requires -Version 5.1
[CmdletBinding()]
param(
    [string]$RootDir   = (Get-Location).Path,
    [string]$Vo60Path  = "assets\audio\vo_60s.wav",
    [string]$Bed60Path = "assets\audio\bed_60s.wav",
    [string]$Vo30Path  = "assets\audio\vo_30s.wav",
    [string]$OutDir    = "build\advert"
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

foreach ($tool in @("ffmpeg", "ffprobe")) {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) {
        throw "Missing '$tool' in PATH. Install FFmpeg and retry."
    }
}

$OutFull  = Join-Path $RootDir $OutDir
$Seg16Dir = Join-Path $OutFull "segments_16x9"
$Seg9Dir  = Join-Path $OutFull "segments_9x16"
$CapDir   = Join-Path $RootDir "assets\captures"
$BrandDir = Join-Path $RootDir "stitch_spatialops_flightdeck_dashboard\assets\brand"
New-Item -ItemType Directory -Force -Path $OutFull, $Seg16Dir, $Seg9Dir, $CapDir | Out-Null

# SpatialOps Palette Tokens
$BgObsidian = "0x0B0A10"
$CyanHex    = "0x00F2FF"
$Alabaster  = "0xF8FAFC"
$FontBold   = "C\:/Windows/Fonts/segoeuib.ttf"
$FontMono   = "C\:/Windows/Fonts/consolab.ttf"

# Prefer live MP4 capture in assets\captures\, else match .png / .jpg / .jpeg in assets\brand\
function Resolve-BeatMedia([string]$CaptureName, [string]$BrandBaseName) {
    if ($CaptureName) {
        $capPath = Join-Path $CapDir $CaptureName
        if (Test-Path $capPath) { return $capPath }
    }
    foreach ($ext in @(".png", ".jpg", ".jpeg")) {
        $cand = Join-Path $BrandDir ($BrandBaseName + $ext)
        if (Test-Path $cand) { return $cand }
    }
    return (Join-Path $BrandDir ($BrandBaseName + ".png"))
}

$Assets = @{
    HookChaos     = Resolve-BeatMedia "01_hook.mp4"     "hook_chaos_leak"
    Pipeline6     = Resolve-BeatMedia "02_intro.mp4"    "pipeline_six_stage"
    SpatialOpsPdf = Join-Path $RootDir "data\examples\spatialops_preview.png"
    SLCreations   = Join-Path $RootDir "data\examples\slcreations_preview.png"
    DefiantFungi  = Join-Path $RootDir "data\examples\defiant_fungi_preview.png"
    WhiteLabel    = Join-Path $RootDir "data\examples\it_whitelabel_preview.png"
    QdrantDiagram = Resolve-BeatMedia ""                "qdrant_firewall_diagram"
    LocalHardware = Resolve-BeatMedia "06_hardware.mp4" "local_hardware_stack"
    CompassEmblem = Join-Path $BrandDir "spatialops-compass-emblem.png"
    Wordmark      = Join-Path $BrandDir "spatialops-flightdeck-wordmark.png"
}

Write-Host "`n[1/4] Checking local assets..." -ForegroundColor Cyan
foreach ($k in ($Assets.Keys | Sort-Object)) {
    $p = $Assets[$k]
    $exists = Test-Path $p
    $tag = if ($exists) { "OK (" + [System.IO.Path]::GetExtension($p).ToUpper() + ")" } else { "MISSING (obsidian card)" }
    Write-Host ("  {0,-15} : {1}" -f $k, $tag) -ForegroundColor $(if ($exists) { "Green" } else { "Yellow" })
}

function Escape-DrawText([string]$Text) {
    return $Text.Replace("\", "\\").Replace(":", "\:").Replace("'", "\'")
}

function Get-EvenInt([double]$Val) {
    $n = [int][Math]::Round($Val)
    return ($n - ($n % 2))
}

function New-BeatSegment {
    param(
        [string]$OutFile,
        [int]$Width,
        [int]$Height,
        [double]$Duration,
        [string]$Headline,
        [string]$Subline,
        [string]$MediaPath = "",
        [string]$AccentColor = $CyanHex
    )

    $hText = Escape-DrawText $Headline
    $sText = Escape-DrawText $Subline
    $hSize = [int][Math]::Round($Width * 0.036)
    $sSize = [int][Math]::Round($Width * 0.019)
    $yHead = [int][Math]::Round($Height * 0.84)
    $ySub  = [int][Math]::Round($Height * 0.90)

    $textFilter = "drawtext=fontfile='${FontBold}':text='${hText}':expansion=none:fontcolor=${Alabaster}:fontsize=${hSize}:x=(w-text_w)/2:y=${yHead}," +
                  "drawtext=fontfile='${FontMono}':text='${sText}':expansion=none:fontcolor=${AccentColor}:fontsize=${sSize}:x=(w-text_w)/2:y=${ySub}"

    if ($MediaPath -and (Test-Path $MediaPath)) {
        $padW   = Get-EvenInt ($Width * 0.84)
        $padH   = Get-EvenInt ($Height * 0.72)
        $ext    = [System.IO.Path]::GetExtension($MediaPath).ToLowerInvariant()
        $frames = [int][Math]::Ceiling($Duration * 30)

        if ($ext -in @(".mp4", ".mov", ".mkv", ".webm")) {
            $fc = "[0:v]scale=${padW}:${padH}:force_original_aspect_ratio=decrease,fps=30[fg];" +
                  "color=c=${BgObsidian}:s=${Width}x${Height}:d=${Duration}:r=30[bg];" +
                  "[bg][fg]overlay=(W-w)/2:(H-h)*0.40,${textFilter},format=yuv420p[v]"

            & ffmpeg -y -loglevel error `
                -stream_loop -1 -t $Duration -i $MediaPath `
                -filter_complex $fc -map "[v]" -an `
                -c:v libx264 -preset fast -crf 18 -r 30 -t $Duration $OutFile
        } else {
            $fc = "[0:v]scale=${padW}:${padH}:force_original_aspect_ratio=decrease," +
                  "pad=${padW}:${padH}:(ow-iw)/2:(oh-ih)/2:color=${BgObsidian}," +
                  "zoompan=z='min(zoom+0.00035,1.05)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=${frames}:s=${padW}x${padH}:fps=30[fg];" +
                  "color=c=${BgObsidian}:s=${Width}x${Height}:d=${Duration}:r=30[bg];" +
                  "[bg][fg]overlay=(W-w)/2:(H-h)*0.40,${textFilter},format=yuv420p[v]"

            & ffmpeg -y -loglevel error `
                -i $MediaPath `
                -filter_complex $fc -map "[v]" `
                -c:v libx264 -preset fast -crf 18 -r 30 -t $Duration $OutFile
        }
    } else {
        $fc = "color=c=${BgObsidian}:s=${Width}x${Height}:d=${Duration}:r=30,${textFilter},format=yuv420p"
        & ffmpeg -y -loglevel error `
            -f lavfi -i $fc `
            -c:v libx264 -preset fast -crf 18 -r 30 -t $Duration $OutFile
    }
}

function New-EndCard {
    param([string]$OutFile, [int]$Width, [int]$Height, [double]$Duration)

    $hSize = [int][Math]::Round($Width * 0.032)
    $ySub  = [int][Math]::Round($Height * 0.80)
    $sub   = Escape-DrawText "SPATIALOPS, LLC  |  BUILT TO SHIP."

    if ((Test-Path $Assets.CompassEmblem) -and (Test-Path $Assets.Wordmark)) {
        $embW = Get-EvenInt ($Width * 0.16)
        $wmW  = Get-EvenInt ($Width * 0.42)
        $fc = "color=c=${BgObsidian}:s=${Width}x${Height}:d=${Duration}:r=30[bg];" +
              "[0:v]scale=${embW}:-1[emb];" +
              "[1:v]scale=${wmW}:-1[wm];" +
              "[bg][emb]overlay=(W-w)/2:(H*0.26)-(h/2)[b1];" +
              "[b1][wm]overlay=(W-w)/2:(H*0.56)-(h/2)," +
              "drawtext=fontfile='${FontMono}':text='${sub}':expansion=none:fontcolor=${CyanHex}:fontsize=${hSize}:x=(w-text_w)/2:y=${ySub},format=yuv420p[v]"

        & ffmpeg -y -loglevel error `
            -loop 1 -t $Duration -i $Assets.CompassEmblem `
            -loop 1 -t $Duration -i $Assets.Wordmark `
            -filter_complex $fc -map "[v]" `
            -c:v libx264 -preset fast -crf 18 -r 30 -t $Duration $OutFile
    } else {
        New-BeatSegment -OutFile $OutFile -Width $Width -Height $Height -Duration $Duration `
            -Headline "SPATIALOPS FLIGHT DECK" -Subline "SPATIALOPS, LLC  |  BUILT TO SHIP."
    }
}

function Merge-Cut {
    param(
        [string[]]$Segments,
        [string]$OutMp4,
        [string]$VoFile,
        [string]$BedFile,
        [double]$TotalDuration,
        [bool]$ApplyDropout36 = $false
    )

    $listFile = [System.IO.Path]::ChangeExtension($OutMp4, ".concat.txt")
    $Segments | ForEach-Object { "file '$($_.Replace('\','/'))'" } | Set-Content -Encoding ASCII $listFile

    $videoOnly = [System.IO.Path]::ChangeExtension($OutMp4, ".nosound.mp4")
    & ffmpeg -y -loglevel error -f concat -safe 0 -i $listFile -c copy $videoOnly

    $hasVo  = $VoFile  -and (Test-Path $VoFile)
    $hasBed = $BedFile -and (Test-Path $BedFile)

    if ($hasVo -and $hasBed) {
        $bedFilter = if ($ApplyDropout36) {
            "[2:a]volume=0.22,volume=enable='between(t,36,37)':volume=0[bed]"
        } else {
            "[2:a]volume=0.22[bed]"
        }
        $fc = "[1:a]volume=1.0[vo];${bedFilter};[vo][bed]amix=inputs=2:duration=first:dropout_transition=0[a]"
        & ffmpeg -y -loglevel error -i $videoOnly -i $VoFile -i $BedFile `
            -filter_complex $fc -map 0:v -map "[a]" -c:v copy -c:a aac -b:a 192k -t $TotalDuration $OutMp4
    } elseif ($hasVo) {
        & ffmpeg -y -loglevel error -i $videoOnly -i $VoFile `
            -map 0:v -map 1:a -c:v copy -c:a aac -b:a 192k -t $TotalDuration $OutMp4
    } else {
        & ffmpeg -y -loglevel error -i $videoOnly -f lavfi -t $TotalDuration -i anullsrc=r=48000:cl=stereo `
            -map 0:v -map 1:a -c:v copy -c:a aac -b:a 128k -shortest $OutMp4
    }

    Remove-Item -Force $videoOnly, $listFile -ErrorAction SilentlyContinue
}

# --- [2/4] 60s 16:9 MASTER ---
Write-Host "`n[2/4] Rendering 60s 16:9 master..." -ForegroundColor Cyan
$W16 = 1920; $H16 = 1080
$S16 = @(
    (Join-Path $Seg16Dir "01_hook.mp4"),
    (Join-Path $Seg16Dir "02_intro.mp4"),
    (Join-Path $Seg16Dir "03_pipeline.mp4"),
    (Join-Path $Seg16Dir "04a_slcreations.mp4"),
    (Join-Path $Seg16Dir "04b_defiantfungi.mp4"),
    (Join-Path $Seg16Dir "04c_whitelabel.mp4"),
    (Join-Path $Seg16Dir "05_firewall.mp4"),
    (Join-Path $Seg16Dir "06_hardware.mp4"),
    (Join-Path $Seg16Dir "07_endcard.mp4")
)

New-BeatSegment -OutFile $S16[0] -Width $W16 -Height $H16 -Duration 6.0  -Headline "STOP JUGGLING TOOLS."                -Subline "SLOW  |  LEAKS DATA"                           -MediaPath $Assets.HookChaos     -AccentColor "0xD030F0"
New-BeatSegment -OutFile $S16[1] -Width $W16 -Height $H16 -Duration 8.0  -Headline "SPATIALOPS FLIGHT DECK"              -Subline "SIX-STAGE PIPELINE  |  INTAKE TO PAID"         -MediaPath $Assets.Pipeline6
New-BeatSegment -OutFile $S16[2] -Width $W16 -Height $H16 -Duration 12.0 -Headline "STAGE 00 -> 01 -> 02"                -Subline "INTAKE  |  SPECS  |  BOM, CAD & PDF"           -MediaPath $Assets.SpatialOpsPdf
New-BeatSegment -OutFile $S16[3] -Width $W16 -Height $H16 -Duration 3.4  -Headline "MULTI-BRAND SKINS"                   -Subline "SLCREATIONS  |  HERITAGE GOLD"                 -MediaPath $Assets.SLCreations
New-BeatSegment -OutFile $S16[4] -Width $W16 -Height $H16 -Duration 3.3  -Headline "MULTI-BRAND SKINS"                   -Subline "DEFIANT FUNGI  |  WOODCUT"                     -MediaPath $Assets.DefiantFungi
New-BeatSegment -OutFile $S16[5] -Width $W16 -Height $H16 -Duration 3.3  -Headline "MULTI-BRAND SKINS"                   -Subline "PARTNER IT  |  ZERO PARENT MARKS"              -MediaPath $Assets.WhiteLabel
New-BeatSegment -OutFile $S16[6] -Width $W16 -Height $H16 -Duration 11.0 -Headline "STAGE 03 INVOICES  |  STAGE 05 ZIPS" -Subline "TWO-TIER QDRANT FIREWALL  |  0 LEAKS"           -MediaPath $Assets.QdrantDiagram
New-BeatSegment -OutFile $S16[7] -Width $W16 -Height $H16 -Duration 7.0  -Headline "100% YOUR HARDWARE"                  -Subline "SQLITE  |  OLLAMA  |  TYPST  |  95/95 GREEN"   -MediaPath $Assets.LocalHardware
New-EndCard     -OutFile $S16[8] -Width $W16 -Height $H16 -Duration 6.0

$Master60 = Join-Path $OutFull "SpatialOps_FlightDeck_60s_16x9_Master.mp4"
Merge-Cut -Segments $S16 -OutMp4 $Master60 `
    -VoFile (Join-Path $RootDir $Vo60Path) `
    -BedFile (Join-Path $RootDir $Bed60Path) `
    -TotalDuration 60.0 -ApplyDropout36 $true

# --- [3/4] 30s 9:16 SOCIAL MASTER ---
Write-Host "[3/4] Rendering 30s 9:16 social master..." -ForegroundColor Cyan
$W9 = 1080; $H9 = 1920
$S9 = @(
    (Join-Path $Seg9Dir "01_hook.mp4"),
    (Join-Path $Seg9Dir "02_pipeline.mp4"),
    (Join-Path $Seg9Dir "03a_slcreations.mp4"),
    (Join-Path $Seg9Dir "03b_defiantfungi.mp4"),
    (Join-Path $Seg9Dir "03c_whitelabel.mp4"),
    (Join-Path $Seg9Dir "04_hardware.mp4"),
    (Join-Path $Seg9Dir "05_endcard.mp4")
)

New-BeatSegment -OutFile $S9[0] -Width $W9 -Height $H9 -Duration 4.0 -Headline "STOP JUGGLING TOOLS."     -Subline "SLOW  |  LEAKS DATA"                     -MediaPath $Assets.HookChaos     -AccentColor "0xD030F0"
New-BeatSegment -OutFile $S9[1] -Width $W9 -Height $H9 -Duration 9.0 -Headline "STAGE 00 -> 05 PIPELINE"  -Subline "INTAKE  |  SPECS  |  BOM, CAD & PDF"     -MediaPath $Assets.SpatialOpsPdf
New-BeatSegment -OutFile $S9[2] -Width $W9 -Height $H9 -Duration 2.7 -Headline "MULTI-BRAND  |  0 LEAKS"  -Subline "SLCREATIONS"                             -MediaPath $Assets.SLCreations
New-BeatSegment -OutFile $S9[3] -Width $W9 -Height $H9 -Duration 2.7 -Headline "MULTI-BRAND  |  0 LEAKS"  -Subline "DEFIANT FUNGI"                           -MediaPath $Assets.DefiantFungi
New-BeatSegment -OutFile $S9[4] -Width $W9 -Height $H9 -Duration 2.6 -Headline "MULTI-BRAND  |  0 LEAKS"  -Subline "WHITE-LABEL PARTNER IT"                  -MediaPath $Assets.WhiteLabel
New-BeatSegment -OutFile $S9[5] -Width $W9 -Height $H9 -Duration 5.0 -Headline "TWO-TIER QDRANT FIREWALL" -Subline "LOCAL OLLAMA  |  TYPST  |  95/95 GREEN"  -MediaPath $Assets.QdrantDiagram
New-EndCard     -OutFile $S9[6] -Width $W9 -Height $H9 -Duration 4.0

$Social30 = Join-Path $OutFull "SpatialOps_FlightDeck_30s_9x16_SocialMaster.mp4"
Merge-Cut -Segments $S9 -OutMp4 $Social30 `
    -VoFile (Join-Path $RootDir $Vo30Path) `
    -BedFile (Join-Path $RootDir $Bed60Path) `
    -TotalDuration 30.0 -ApplyDropout36 $false

# --- [4/4] VERIFICATION ---
Write-Host "`n[4/4] Verifying rendered outputs..." -ForegroundColor Cyan
foreach ($out in @($Master60, $Social30)) {
    if (Test-Path $out) {
        $mb  = [Math]::Round((Get-Item $out).Length / 1MB, 2)
        $dur = (& ffprobe -v error -show_entries format=duration -of default=noprint_wrappers=1:nokey=1 $out).Trim()
        Write-Host ("  PASS: {0} ({1} MB, {2}s)" -f (Split-Path $out -Leaf), $mb, [Math]::Round([double]$dur, 2)) -ForegroundColor Green
    } else {
        Write-Host ("  FAIL: Missing {0}" -f $out) -ForegroundColor Red
    }
}
