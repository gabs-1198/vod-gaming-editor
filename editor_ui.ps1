param(
    [Parameter(Position = 0)]
    [string]$ClipPath = ""
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$EngineRoot = $PSScriptRoot
$MainPy = Join-Path $EngineRoot "main.py"
$LocalPython = Join-Path $EngineRoot ".venv\Scripts\python.exe"
$SharedPython = "C:\Users\Usuario\Downloads\Projetos\skills\video-agents\.venv\Scripts\python.exe"

if (Test-Path -LiteralPath $LocalPython) {
    $PythonExe = $LocalPython
} elseif (Test-Path -LiteralPath $SharedPython) {
    $PythonExe = $SharedPython
} else {
    Write-Host "ERRO: Nenhum ambiente Python (.venv) encontrado em:" -ForegroundColor Red
    Write-Host "  - $LocalPython"
    Write-Host "  - $SharedPython"
    exit 1
}

if (-not (Test-Path -LiteralPath $MainPy)) {
    Write-Host "ERRO: main.py nao encontrado em $MainPy" -ForegroundColor Red
    exit 1
}

function Normalize-ClipPath {
    param([string]$RawPath)
    if ([string]::IsNullOrWhiteSpace($RawPath)) { return "" }
    $p = $RawPath.Trim()
    if ($p.StartsWith("& ")) {
        $p = $p.Substring(2).Trim()
    }
    if (($p.StartsWith('"') -and $p.EndsWith('"')) -or ($p.StartsWith("'") -and $p.EndsWith("'"))) {
        if ($p.Length -ge 2) {
            $p = $p.Substring(1, $p.Length - 2).Trim()
        }
    }
    return $p
}

function Prompt-ClipPath {
    param([string]$InitialPath = "")
    $candidate = Normalize-ClipPath $InitialPath
    while ($true) {
        if ($candidate) {
            if ($candidate.ToLowerInvariant() -eq "pular") {
                return ""
            }
            if (Test-Path -LiteralPath $candidate -PathType Leaf) {
                return (Resolve-Path -LiteralPath $candidate).Path
            }
            Write-Host "Arquivo nao encontrado: $candidate" -ForegroundColor Yellow
        }
        Write-Host ""
        Write-Host "Cole ou arraste aqui o caminho do clipe/VOD (ou digite 'pular' para opcoes globais):" -ForegroundColor Cyan
        $raw = Read-Host "Caminho"
        $candidate = Normalize-ClipPath $raw
    }
}

function Get-ClipSummary {
    param([string]$Path)
    if (-not $Path -or -not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        return $null
    }
    $item = Get-Item -LiteralPath $Path
    $sizeMb = [math]::Round($item.Length / 1MB, 2)
    $metaText = ""
    Push-Location $EngineRoot
    try {
        $pyCode = "import sys, pathlib; from core.media import probe_video; i = probe_video(pathlib.Path(sys.argv[1])); print(f'{i.duration_sec:.1f}|{i.width}x{i.height}|{i.fps:.1f}')"
        $out = & $PythonExe -c $pyCode $Path 2>$null
        if ($LASTEXITCODE -eq 0 -and $out) {
            $parts = ($out | Select-Object -Last 1).ToString().Trim().Split("|")
            if ($parts.Count -eq 3) {
                $dur = [double]::Parse($parts[0], [System.Globalization.CultureInfo]::InvariantCulture)
                $ts = [TimeSpan]::FromSeconds($dur)
                $durFmt = if ($ts.TotalHours -ge 1) { "{0:hh\:mm\:ss}" -f $ts } else { "{0:mm\:ss}" -f $ts }
                $metaText = "$durFmt | $($parts[1]) @ $($parts[2])fps | $sizeMb MB"
            }
        }
    } catch {
        $metaText = ""
    } finally {
        Pop-Location
    }
    if (-not $metaText) {
        $metaText = "$sizeMb MB"
    }
    return [PSCustomObject]@{
        Name = $item.Name
        FullPath = $item.FullName
        Summary = $metaText
    }
}

function Read-Default {
    param(
        [string]$Prompt,
        [string]$Default = ""
    )
    if ($Default -ne "") {
        $ans = Read-Host "$Prompt [$Default]"
        if ([string]::IsNullOrWhiteSpace($ans)) { return $Default }
        return $ans.Trim()
    } else {
        $ans = Read-Host "$Prompt"
        return $ans.Trim()
    }
}

function Read-YesNo {
    param(
        [string]$Prompt,
        [bool]$DefaultYes = $false
    )
    $hint = if ($DefaultYes) { "S/n" } else { "s/N" }
    while ($true) {
        $ans = (Read-Host "$Prompt [$hint]").Trim().ToLowerInvariant()
        if ($ans -eq "") { return $DefaultYes }
        if ($ans -in @("s", "sim", "y", "yes")) { return $true }
        if ($ans -in @("n", "nao", "no")) { return $false }
        Write-Host "Responda com S ou N." -ForegroundColor Yellow
    }
}

function Read-Choice {
    param(
        [string]$Title,
        [string[]]$Options,
        [int]$DefaultIndex = 0
    )
    Write-Host ""
    Write-Host $Title -ForegroundColor Cyan
    for ($i = 0; $i -lt $Options.Count; $i++) {
        $num = $i + 1
        $mark = if ($i -eq $DefaultIndex) { " (padrao)" } else { "" }
        Write-Host ("  [{0}] {1}{2}" -f $num, $Options[$i], $mark)
    }
    while ($true) {
        $raw = (Read-Host ("Escolha [1-{0}] (Enter = {1})" -f $Options.Count, ($DefaultIndex + 1))).Trim()
        if ($raw -eq "") { return $Options[$DefaultIndex] }
        $idx = 0
        if ([int]::TryParse($raw, [ref]$idx) -and $idx -ge 1 -and $idx -le $Options.Count) {
            return $Options[$idx - 1]
        }
        Write-Host "Opcao invalida." -ForegroundColor Yellow
    }
}

function Read-GameChoice {
    Write-Host ""
    Write-Host "Jogo / Preset visual (--game):" -ForegroundColor Cyan
    $items = @(
        @{ Value = "auto";     Label = "auto     - Automatico (preset padrao)" },
        @{ Value = "lol";      Label = "lol      - LoL (Ilha das Lendas: cam 40% + divisoria roxa + legenda centro-baixo, ate 55s)" },
        @{ Value = "valorant"; Label = "valorant - Valorant (TcK10: cam 42,7% + legenda verde-neon na divisoria, ate 45s)" },
        @{ Value = "deadlock"; Label = "deadlock - Deadlock (Pinnkpawz: blur + 1:1 centralizado, sem legenda falada padrao, ate 22s)" },
        @{ Value = "generic";  Label = "generic  - Generico (estilo padrao)" }
    )
    for ($i = 0; $i -lt $items.Count; $i++) {
        $num = $i + 1
        $mark = if ($i -eq 0) { " (padrao)" } else { "" }
        Write-Host ("  [{0}] {1}{2}" -f $num, $items[$i].Label, $mark)
    }
    while ($true) {
        $raw = (Read-Host "Escolha [1-5] (Enter = 1)").Trim()
        if ($raw -eq "") { return $items[0].Value }
        $idx = 0
        if ([int]::TryParse($raw, [ref]$idx) -and $idx -ge 1 -and $idx -le $items.Count) {
            return $items[$idx - 1].Value
        }
        Write-Host "Opcao invalida." -ForegroundColor Yellow
    }
}

function Ask-WatermarkArg {
    param([System.Collections.Generic.List[string]]$ArgList)
    $wm = Read-Default -Prompt "Marca d'agua opcional (--watermark, ex: 'TTV /seu_canal', vazio = CHANNEL_HANDLE/.env)" -Default ""
    if ($wm -ne "") {
        $ArgList.Add("--watermark")
        $ArgList.Add($wm)
    }
}

function Format-CliPreview {
    param(
        [string]$Exe,
        [string[]]$CmdArgs
    )
    $parts = New-Object System.Collections.Generic.List[string]
    $parts.Add((Split-Path -Leaf $Exe))
    foreach ($a in $CmdArgs) {
        if ($a -match "\s") {
            $parts.Add('"' + $a + '"')
        } else {
            $parts.Add($a)
        }
    }
    return ($parts -join " ")
}

function Invoke-EditorCommand {
    param(
        [string[]]$CliArgs,
        [string]$Label = "Executando"
    )
    $fullArgs = @($MainPy) + $CliArgs
    Write-Host ""
    Write-Host "Comando a executar:" -ForegroundColor DarkCyan
    Write-Host "  $(Format-CliPreview -Exe $PythonExe -CmdArgs $fullArgs)" -ForegroundColor Gray
    Write-Host ""
    if (-not (Read-YesNo -Prompt "Confirmar execucao?" -DefaultYes $true)) {
        Write-Host "Operacao cancelada." -ForegroundColor Yellow
        return
    }

    Write-Host ""
    Write-Host "=== $Label ===" -ForegroundColor Green
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    Push-Location $EngineRoot
    try {
        & $PythonExe @fullArgs
        $code = $LASTEXITCODE
    } finally {
        Pop-Location
    }
    $sw.Stop()
    Write-Host ""
    if ($code -eq 0) {
        Write-Host ("Concluido com sucesso em {0:N1}s." -f $sw.Elapsed.TotalSeconds) -ForegroundColor Green
    } else {
        Write-Host ("Finalizado com erro (codigo {0}) apos {1:N1}s." -f $code, $sw.Elapsed.TotalSeconds) -ForegroundColor Red
    }
    Read-Host "Pressione Enter para voltar ao menu"
}

function Invoke-TestSuite {
    Write-Host ""
    Write-Host "=== Executando Testes Unitarios ===" -ForegroundColor Green
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    Push-Location $EngineRoot
    try {
        & $PythonExe -m unittest tests/test_pipeline_units.py -v
        $code = $LASTEXITCODE
    } finally {
        Pop-Location
    }
    $sw.Stop()
    Write-Host ""
    if ($code -eq 0) {
        Write-Host ("Testes passaram em {0:N1}s." -f $sw.Elapsed.TotalSeconds) -ForegroundColor Green
    } else {
        Write-Host ("Testes falharam (codigo {0})." -f $code) -ForegroundColor Red
    }
    Read-Host "Pressione Enter para voltar ao menu"
}

function Ensure-ClipSelected {
    param([ref]$CurrentClip)
    if (-not $CurrentClip.Value -or -not (Test-Path -LiteralPath $CurrentClip.Value -PathType Leaf)) {
        Write-Host "Esta acao precisa de um arquivo de video selecionado." -ForegroundColor Yellow
        $CurrentClip.Value = Prompt-ClipPath
    }
    return [bool]($CurrentClip.Value)
}

function Ask-DeadTimeArgs {
    param([System.Collections.Generic.List[string]]$ArgList)
    $ArgList.Add("--cut-dead-time")
    $dtMode = Read-Choice -Title "Modo de corte de tempo morto:" -Options @("audio_visual", "audio_only") -DefaultIndex 0
    $ArgList.Add("--dead-time-mode")
    $ArgList.Add($dtMode)
    $noise = Read-Default -Prompt "Limite de silencio em dB (--noise-db)" -Default "-35.0"
    $ArgList.Add("--noise-db")
    $ArgList.Add($noise)
    $minSil = Read-Default -Prompt "Duracao minima do silencio em segundos (--min-silence)" -Default "4.0"
    $ArgList.Add("--min-silence")
    $ArgList.Add($minSil)
}

function Show-Header {
    param([string]$CurrentClip)
    Clear-Host
    Write-Host "==================================================================" -ForegroundColor Cyan
    Write-Host "            VOD GAMING EDITOR - INTERFACE POWERSHELL              " -ForegroundColor White
    Write-Host "==================================================================" -ForegroundColor Cyan
    if ($CurrentClip) {
        $info = Get-ClipSummary -Path $CurrentClip
        if ($info) {
            Write-Host " Clipe/VOD : $($info.Name)" -ForegroundColor Green
            Write-Host " Caminho   : $($info.FullPath)" -ForegroundColor Gray
            Write-Host " Detalhes  : $($info.Summary)" -ForegroundColor DarkYellow
        }
    } else {
        Write-Host " Clipe/VOD : (nenhum selecionado - apenas acoes globais)" -ForegroundColor Yellow
    }
    Write-Host "------------------------------------------------------------------" -ForegroundColor DarkGray
    Write-Host " ACOES NO CLIPE / VOD:" -ForegroundColor White
    Write-Host "  [1] Formatar Clipe Vertical 9:16 + Legendas  (format-clip)"
    Write-Host "  [2] Apenas Vertical 9:16 sem Legendas        (format-clip --no-subtitles)"
    Write-Host "  [3] Apenas Legendas Sincronizadas            (subtitle-clip)"
    Write-Host "  [4] Apenas Cortar Tempo Morto (0 tokens)     (cut-dead-time)"
    Write-Host "  [5] Apenas Separar Partidas                  (split-matches)"
    Write-Host "  [6] Apenas Encontrar Melhores Jogadas        (watch)"
    Write-Host "  [7] Pipeline Completo Configuravel           (process - combinar agentes)"
    Write-Host "  [8] Apenas Detectar Layout / Webcam          (detect-layout)"
    Write-Host ""
    Write-Host " GESTAO DO PIPELINE E UTILITARIOS:" -ForegroundColor White
    Write-Host "  [9]  Revisar / Listar Clipes no Banco        (review)"
    Write-Host "  [10] Aprovar Clipes                          (approve)"
    Write-Host "  [11] Produzir Clipes Aprovados               (produce)"
    Write-Host "  [12] Ver Consumo de Tokens por Agente        (stats)"
    Write-Host "  [13] Sincronizar / Checar Skill Global       (skill-sync)"
    Write-Host "  [14] Rodar Testes Unitarios                  (unittest)"
    Write-Host "  [15] Abrir Pasta output\ e Ver Status/Log"
    Write-Host "  [16] Ver Presets de Edicao por Jogo          (game_presets)"
    Write-Host "  [17] Metricas e Auto-Melhoria de Agentes     (log-metrics / self-improve)"
    Write-Host "  [18] Agente de Qualidade de Audio            (audio-quality - nivelar/normalizar)"
    Write-Host ""
    Write-Host "  [C] Trocar caminho do clipe   |   [0] Sair" -ForegroundColor DarkCyan
    Write-Host "==================================================================" -ForegroundColor Cyan
}

# Inicio da sessao interativa
$activeClip = Prompt-ClipPath -InitialPath $ClipPath

while ($true) {
    Show-Header -CurrentClip $activeClip
    $choice = (Read-Host "Escolha uma opcao").Trim().ToUpperInvariant()

    switch ($choice) {
        "1" {
            if (-not (Ensure-ClipSelected ([ref]$activeClip))) { break }
            $cli = New-Object System.Collections.Generic.List[string]
            $cli.Add("format-clip")
            $cli.Add($activeClip)
            $game = Read-GameChoice
            $cli.Add("--game"); $cli.Add($game)
            if ($game -eq "deadlock") {
                Write-Host "Nota: preset 'deadlock' ja omite legenda falada por padrao e destaca --hook / --watermark nas areas borradas." -ForegroundColor DarkYellow
            }
            $layout = Read-Choice -Title "Layout vertical (--layout):" -Options @("auto", "gameplay_facecam_split", "gameplay_blurred_bg", "gameplay_center_crop", "talking_head") -DefaultIndex 0
            $cli.Add("--layout"); $cli.Add($layout)

            $subMode = Read-Choice -Title "Modo de legenda:" -Options @("Local (0 tokens - rapido)", "Destaques com IA (--llm-captions)", "Sem legendas (--no-subtitles)") -DefaultIndex 0
            if ($subMode -like "*--llm-captions*") {
                $cli.Add("--llm-captions")
            } elseif ($subMode -like "*--no-subtitles*") {
                $cli.Add("--no-subtitles")
            }

            if (Read-YesNo -Prompt "Remover tempo morto / silencios internos (--cut-dead-time)?" -DefaultYes $false) {
                Ask-DeadTimeArgs -ArgList $cli
            }

            $startSec = Read-Default -Prompt "Inicio opcional em segundos (--start)" -Default "0"
            if ($startSec -ne "0" -and $startSec -ne "") {
                $cli.Add("--start"); $cli.Add($startSec)
            }
            $endSec = Read-Default -Prompt "Fim opcional em segundos (--end, vazio = ate o fim)" -Default ""
            if ($endSec -ne "") {
                $cli.Add("--end"); $cli.Add($endSec)
            }
            $hook = Read-Default -Prompt "Texto de gancho no topo (--hook, vazio = nenhum)" -Default ""
            if ($hook -ne "") {
                $cli.Add("--hook"); $cli.Add($hook)
            }
            Ask-WatermarkArg -ArgList $cli
            $title = Read-Default -Prompt "Titulo opcional para nomear o arquivo (--title, vazio = nome do arquivo)" -Default ""
            if ($title -ne "") {
                $cli.Add("--title"); $cli.Add($title)
            }

            Invoke-EditorCommand -CliArgs $cli.ToArray() -Label "Formatando Clipe (format-clip)"
        }
        "2" {
            if (-not (Ensure-ClipSelected ([ref]$activeClip))) { break }
            $cli = New-Object System.Collections.Generic.List[string]
            $cli.Add("format-clip")
            $cli.Add($activeClip)
            $cli.Add("--no-subtitles")
            $game = Read-GameChoice
            $cli.Add("--game"); $cli.Add($game)
            $layout = Read-Choice -Title "Layout vertical (--layout):" -Options @("auto", "gameplay_facecam_split", "gameplay_blurred_bg", "gameplay_center_crop", "talking_head") -DefaultIndex 0
            $cli.Add("--layout"); $cli.Add($layout)
            if (Read-YesNo -Prompt "Remover tempo morto (--cut-dead-time)?" -DefaultYes $false) {
                Ask-DeadTimeArgs -ArgList $cli
            }
            $startSec = Read-Default -Prompt "Inicio opcional em segundos (--start)" -Default "0"
            if ($startSec -ne "0" -and $startSec -ne "") {
                $cli.Add("--start"); $cli.Add($startSec)
            }
            $endSec = Read-Default -Prompt "Fim opcional em segundos (--end, vazio = ate o fim)" -Default ""
            if ($endSec -ne "") {
                $cli.Add("--end"); $cli.Add($endSec)
            }
            $title = Read-Default -Prompt "Titulo opcional (--title)" -Default ""
            if ($title -ne "") {
                $cli.Add("--title"); $cli.Add($title)
            }
            Invoke-EditorCommand -CliArgs $cli.ToArray() -Label "Vertical 9:16 sem Legendas"
        }
        "3" {
            if (-not (Ensure-ClipSelected ([ref]$activeClip))) { break }
            $cli = New-Object System.Collections.Generic.List[string]
            $cli.Add("subtitle-clip")
            $cli.Add($activeClip)
            $game = Read-GameChoice
            $cli.Add("--game"); $cli.Add($game)
            if (Read-YesNo -Prompt "Usar Gemini para escolher palavras de destaque (--llm-captions)?" -DefaultYes $false) {
                $cli.Add("--llm-captions")
            }
            $hook = Read-Default -Prompt "Texto de gancho no topo nos primeiros segundos (--hook, vazio = nenhum)" -Default ""
            if ($hook -ne "") {
                $cli.Add("--hook"); $cli.Add($hook)
            }
            Ask-WatermarkArg -ArgList $cli
            $title = Read-Default -Prompt "Titulo opcional (--title)" -Default ""
            if ($title -ne "") {
                $cli.Add("--title"); $cli.Add($title)
            }
            Invoke-EditorCommand -CliArgs $cli.ToArray() -Label "Legendando Clipe (subtitle-clip)"
        }
        "4" {
            if (-not (Ensure-ClipSelected ([ref]$activeClip))) { break }
            $cli = New-Object System.Collections.Generic.List[string]
            $cli.Add("cut-dead-time")
            $cli.Add($activeClip)
            $dtMode = Read-Choice -Title "Modo de corte:" -Options @("audio_visual", "audio_only") -DefaultIndex 0
            $cli.Add("--dead-time-mode"); $cli.Add($dtMode)
            $noise = Read-Default -Prompt "Limite de silencio em dB (--noise-db)" -Default "-35.0"
            $cli.Add("--noise-db"); $cli.Add($noise)
            $minSil = Read-Default -Prompt "Duracao minima do silencio em segundos (--min-silence)" -Default "4.0"
            $cli.Add("--min-silence"); $cli.Add($minSil)
            if (Read-YesNo -Prompt "Exportar video limpo em MP4 (--out)?" -DefaultYes $true) {
                $baseName = [System.IO.Path]::GetFileNameWithoutExtension($activeClip)
                $defaultOut = Join-Path $EngineRoot ("output\clean\{0}_clean.mp4" -f $baseName)
                $outPath = Read-Default -Prompt "Caminho do arquivo de saida" -Default $defaultOut
                $cli.Add("--out"); $cli.Add($outPath)
            }
            Invoke-EditorCommand -CliArgs $cli.ToArray() -Label "Cortando Tempo Morto (cut-dead-time)"
        }
        "5" {
            if (-not (Ensure-ClipSelected ([ref]$activeClip))) { break }
            $cli = New-Object System.Collections.Generic.List[string]
            $cli.Add("split-matches")
            $cli.Add($activeClip)
            $game = Read-GameChoice
            $cli.Add("--game"); $cli.Add($game)
            if (Read-YesNo -Prompt "Exportar cada partida separada com -c copy (--export-matches)?" -DefaultYes $true) {
                $cli.Add("--export-matches")
            }
            Invoke-EditorCommand -CliArgs $cli.ToArray() -Label "Separando Partidas (split-matches)"
        }
        "6" {
            if (-not (Ensure-ClipSelected ([ref]$activeClip))) { break }
            $cli = New-Object System.Collections.Generic.List[string]
            $cli.Add("watch")
            $cli.Add($activeClip)
            $game = Read-GameChoice
            $cli.Add("--game"); $cli.Add($game)
            $scan = Read-Choice -Title "Modo de varredura (--scan-mode):" -Options @("hybrid", "full") -DefaultIndex 0
            $cli.Add("--scan-mode"); $cli.Add($scan)
            $maxClips = Read-Default -Prompt "Maximo de clipes (--max-clips)" -Default "8"
            $cli.Add("--max-clips"); $cli.Add($maxClips)
            $minScore = Read-Default -Prompt "Score minimo opcional (--min-score, vazio = padrao)" -Default ""
            if ($minScore -ne "") { $cli.Add("--min-score"); $cli.Add($minScore) }
            $maxSec = Read-Default -Prompt "Duracao maxima por clipe em s (--max-clip-sec, vazio = preset do jogo: 55s LoL / 45s Val / 22s Deadlock / 180s padrao)" -Default ""
            if ($maxSec -ne "") { $cli.Add("--max-clip-sec"); $cli.Add($maxSec) }
            if (Read-YesNo -Prompt "Verificar visualmente com frames (--verify-visual)?" -DefaultYes $false) {
                $cli.Add("--verify-visual")
            }
            if (Read-YesNo -Prompt "Gerar previews MP4 dos candidatos (--preview-candidates)?" -DefaultYes $false) {
                $cli.Add("--preview-candidates")
            }
            if (Read-YesNo -Prompt "Auto-aprovar candidatos encontrados (--auto-approve)?" -DefaultYes $false) {
                $cli.Add("--auto-approve")
            }
            Invoke-EditorCommand -CliArgs $cli.ToArray() -Label "Analisando VOD / Clipe (watch)"
        }
        "7" {
            if (-not (Ensure-ClipSelected ([ref]$activeClip))) { break }
            $cli = New-Object System.Collections.Generic.List[string]
            $cli.Add("process")
            $cli.Add($activeClip)
            $game = Read-GameChoice
            $cli.Add("--game"); $cli.Add($game)

            if (Read-YesNo -Prompt "Ativar Agente 1: Separador de Partidas (--split-matches)?" -DefaultYes $false) {
                $cli.Add("--split-matches")
                if (Read-YesNo -Prompt "Exportar arquivos das partidas (--export-matches)?" -DefaultYes $false) {
                    $cli.Add("--export-matches")
                }
            }
            if (Read-YesNo -Prompt "Ativar Agente 2: Removedor de Tempo Morto (--cut-dead-time)?" -DefaultYes $false) {
                Ask-DeadTimeArgs -ArgList $cli
            }

            $scan = Read-Choice -Title "VOD Watcher - Modo de varredura (--scan-mode):" -Options @("hybrid", "full") -DefaultIndex 0
            $cli.Add("--scan-mode"); $cli.Add($scan)
            $maxClips = Read-Default -Prompt "Maximo de clipes (--max-clips)" -Default "8"
            $cli.Add("--max-clips"); $cli.Add($maxClips)
            $minScore = Read-Default -Prompt "Score minimo opcional (--min-score, vazio = padrao)" -Default ""
            if ($minScore -ne "") { $cli.Add("--min-score"); $cli.Add($minScore) }
            $maxSec = Read-Default -Prompt "Duracao maxima por clipe em s (--max-clip-sec, vazio = preset do jogo: 55s LoL / 45s Val / 22s Deadlock / 180s padrao)" -Default ""
            if ($maxSec -ne "") { $cli.Add("--max-clip-sec"); $cli.Add($maxSec) }
            if (Read-YesNo -Prompt "Verificar visualmente (--verify-visual)?" -DefaultYes $false) {
                $cli.Add("--verify-visual")
            }
            if (Read-YesNo -Prompt "Gerar previews dos candidatos (--preview-candidates)?" -DefaultYes $false) {
                $cli.Add("--preview-candidates")
            }

            if (Read-YesNo -Prompt "Auto-aprovar e ja produzir vertical + legenda (--auto-approve)?" -DefaultYes $true) {
                $cli.Add("--auto-approve")
                $layout = Read-Choice -Title "Layout vertical (--layout):" -Options @("auto", "gameplay_facecam_split", "gameplay_blurred_bg", "gameplay_center_crop", "talking_head") -DefaultIndex 0
                $cli.Add("--layout"); $cli.Add($layout)
                $subMode = Read-Choice -Title "Modo de legenda:" -Options @("Local (0 tokens - rapido)", "Destaques com IA (--llm-captions)", "Sem legendas (--no-subtitles)") -DefaultIndex 0
                if ($subMode -like "*--llm-captions*") {
                    $cli.Add("--llm-captions")
                } elseif ($subMode -like "*--no-subtitles*") {
                    $cli.Add("--no-subtitles")
                }
                Ask-WatermarkArg -ArgList $cli
            }
            Invoke-EditorCommand -CliArgs $cli.ToArray() -Label "Pipeline Completo Configuravel (process)"
        }
        "8" {
            if (-not (Ensure-ClipSelected ([ref]$activeClip))) { break }
            $cli = New-Object System.Collections.Generic.List[string]
            $cli.Add("detect-layout")
            $cli.Add($activeClip)
            $sample = Read-Default -Prompt "Segundo especifico para amostrar frame (--sample-sec, vazio = automatico)" -Default ""
            if ($sample -ne "") {
                $cli.Add("--sample-sec"); $cli.Add($sample)
            }
            Invoke-EditorCommand -CliArgs $cli.ToArray() -Label "Detectando Layout / Webcam (detect-layout)"
        }
        "9" {
            $cli = New-Object System.Collections.Generic.List[string]
            $cli.Add("review")
            $vodId = Read-Default -Prompt "Filtrar por vod_id (vazio = todos)" -Default ""
            if ($vodId -ne "") { $cli.Add("--vod-id"); $cli.Add($vodId) }
            $status = Read-Default -Prompt "Filtrar por status (pending_review/approved/rejected/subtitled, vazio = todos)" -Default ""
            if ($status -ne "") { $cli.Add("--status"); $cli.Add($status) }
            if (Read-YesNo -Prompt "Apenas listar tabela sem revisar um a um (--list)?" -DefaultYes $true) {
                $cli.Add("--list")
            }
            Invoke-EditorCommand -CliArgs $cli.ToArray() -Label "Revisar / Listar Clipes (review)"
        }
        "10" {
            $cli = New-Object System.Collections.Generic.List[string]
            $cli.Add("approve")
            if (Read-YesNo -Prompt "Aprovar TODOS os clipes pendentes (--all-pending)?" -DefaultYes $false) {
                $cli.Add("--all-pending")
                $vodId = Read-Default -Prompt "Filtrar por vod_id (vazio = todos)" -Default ""
                if ($vodId -ne "") { $cli.Add("--vod-id"); $cli.Add($vodId) }
            } else {
                $idsRaw = Read-Default -Prompt "Informe os IDs separados por espaco (ex: 1 2 3)" -Default ""
                if (-not $idsRaw) {
                    Write-Host "Nenhum ID informado." -ForegroundColor Yellow
                    Read-Host "Pressione Enter"
                    break
                }
                foreach ($idToken in ($idsRaw -split "\s+")) {
                    if ($idToken) { $cli.Add($idToken) }
                }
            }
            Invoke-EditorCommand -CliArgs $cli.ToArray() -Label "Aprovando Clipes (approve)"
        }
        "11" {
            $cli = New-Object System.Collections.Generic.List[string]
            $cli.Add("produce")
            $vodId = Read-Default -Prompt "Filtrar por vod_id (vazio = todos aprovados)" -Default ""
            if ($vodId -ne "") { $cli.Add("--vod-id"); $cli.Add($vodId) }
            $layout = Read-Choice -Title "Layout vertical (--layout):" -Options @("auto", "gameplay_facecam_split", "gameplay_blurred_bg", "gameplay_center_crop", "talking_head") -DefaultIndex 0
            $cli.Add("--layout"); $cli.Add($layout)
            $subMode = Read-Choice -Title "Modo de legenda:" -Options @("Local (0 tokens - rapido)", "Destaques com IA (--llm-captions)", "Sem legendas (--no-subtitles)") -DefaultIndex 0
            if ($subMode -like "*--llm-captions*") {
                $cli.Add("--llm-captions")
            } elseif ($subMode -like "*--no-subtitles*") {
                $cli.Add("--no-subtitles")
            }
            if (Read-YesNo -Prompt "Cortar tempo morto antes de produzir (--cut-dead-time)?" -DefaultYes $false) {
                Ask-DeadTimeArgs -ArgList $cli
            }
            Ask-WatermarkArg -ArgList $cli
            Invoke-EditorCommand -CliArgs $cli.ToArray() -Label "Produzindo Clipes Aprovados (produce)"
        }
        "12" {
            Invoke-EditorCommand -CliArgs @("stats") -Label "Consumo de Tokens (stats)"
        }
        "13" {
            $cli = New-Object System.Collections.Generic.List[string]
            $cli.Add("skill-sync")
            if (Read-YesNo -Prompt "Apenas verificar sincronia sem gravar (--check)?" -DefaultYes $false) {
                $cli.Add("--check")
            }
            Invoke-EditorCommand -CliArgs $cli.ToArray() -Label "Sincronia de Skill (skill-sync)"
        }
        "14" {
            Invoke-TestSuite
        }
        "15" {
            $outDir = Join-Path $EngineRoot "output"
            $statusFile = Join-Path $EngineRoot "logs\current_status.txt"
            Write-Host ""
            if (Test-Path -LiteralPath $statusFile) {
                Write-Host "Ultimo status (logs\current_status.txt):" -ForegroundColor Cyan
                Get-Content -LiteralPath $statusFile -Encoding UTF8
            } else {
                Write-Host "logs\current_status.txt ainda nao existe." -ForegroundColor Yellow
            }
            Write-Host ""
            if (Read-YesNo -Prompt "Abrir pasta output\ no Explorer?" -DefaultYes $true) {
                if (-not (Test-Path -LiteralPath $outDir)) {
                    New-Item -ItemType Directory -Path $outDir | Out-Null
                }
                Start-Process explorer.exe $outDir
            } else {
                Read-Host "Pressione Enter para voltar ao menu"
            }
        }
        "16" {
            Write-Host ""
            Write-Host "=== Presets de Edicao por Jogo (core/game_presets.py) ===" -ForegroundColor Cyan
            Push-Location $EngineRoot
            try {
                $pyPresets = "from core.game_presets import get_game_preset; from config import Settings; s = Settings.load(); print('CHANNEL_HANDLE / Watermark (.env):', s.channel_watermark or '(vazio)'); [print(f'- {g}: style={p.style_name} | no_cam={p.no_facecam_layout} | sub={p.burn_spoken_subtitles} | max_clip_sec={p.default_max_clip_sec}') for g in ('lol','valorant','deadlock','generic') for p in [get_game_preset(g)]]"
                & $PythonExe -c $pyPresets
            } finally {
                Pop-Location
            }
            Write-Host ""
            Read-Host "Pressione Enter para voltar ao menu"
        }
        "17" {
            $subAct = Read-Choice -Title "Acao de feedback e evolucao:" -Options @("Rodar diagnostico (self-improve)", "Aplicar evolucao de prompts (self-improve --apply)", "Registrar metricas pos-publicacao (log-metrics)") -DefaultIndex 0
            if ($subAct -like "*log-metrics*") {
                $cid = Read-Default -Prompt "ID do clipe (--clip-id)" -Default "1"
                $plat = Read-Default -Prompt "Plataforma (--platform)" -Default "tiktok"
                $views = Read-Default -Prompt "Views" -Default "0"
                $likes = Read-Default -Prompt "Likes" -Default "0"
                $shares = Read-Default -Prompt "Shares" -Default "0"
                $comp = Read-Default -Prompt "Completion %" -Default "0.0"
                Invoke-EditorCommand -CliArgs @("log-metrics", "--clip-id", $cid, "--platform", $plat, "--views", $views, "--likes", $likes, "--shares", $shares, "--completion", $comp) -Label "Registrando Metricas (log-metrics)"
            } elseif ($subAct -like "*--apply*") {
                Invoke-EditorCommand -CliArgs @("self-improve", "--apply") -Label "Aplicando Auto-Melhoria (self-improve --apply)"
            } else {
                Invoke-EditorCommand -CliArgs @("self-improve") -Label "Diagnostico de Auto-Melhoria (self-improve)"
            }
        }
        "18" {
            if (-not (Ensure-ClipSelected ([ref]$activeClip))) { break }
            $cli = New-Object System.Collections.Generic.List[string]
            $cli.Add("audio-quality")
            $cli.Add($activeClip)
            $aqAction = Read-Choice -Title "Acao do Agente de Audio:" -Options @("Processar (nivelar + normalizar)", "Apenas analisar (--analyze-only)") -DefaultIndex 0
            $aqProf = Read-Choice -Title "Perfil de audio (--profile):" -Options @("social", "youtube", "podcast", "broadcast") -DefaultIndex 0
            $cli.Add("--profile"); $cli.Add($aqProf)
            if ($aqAction -like "*--analyze-only*") {
                $cli.Add("--analyze-only")
            } else {
                $aqMode = Read-Choice -Title "Modo (--mode):" -Options @("auto", "level", "normalize") -DefaultIndex 0
                $cli.Add("--mode"); $cli.Add($aqMode)
                if ($aqMode -ne "normalize") {
                    $aqStr = Read-Choice -Title "Intensidade do nivelamento (--strength):" -Options @("balanced", "gentle", "aggressive") -DefaultIndex 0
                    $cli.Add("--strength"); $cli.Add($aqStr)
                }
                if (Read-YesNo -Prompt "Substituir arquivo original (--in-place)?" -DefaultYes $false) {
                    $cli.Add("--in-place")
                }
            }
            Invoke-EditorCommand -CliArgs $cli.ToArray() -Label "Agente de Qualidade de Audio (audio-quality)"
        }
        "C" {
            $activeClip = Prompt-ClipPath
        }
        "0" {
            Write-Host "Ate logo!" -ForegroundColor Cyan
            break
        }
        default {
            Write-Host "Opcao invalida: $choice" -ForegroundColor Yellow
            Start-Sleep -Seconds 1
        }
    }

    if ($choice -eq "0") { break }
}
