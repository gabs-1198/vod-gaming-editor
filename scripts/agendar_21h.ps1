$ErrorActionPreference = "Stop"

$TaskName = "VODEditorRelatorioDiario21h"
$RepoDir = Split-Path -Parent $PSScriptRoot
$BatPath = Join-Path $PSScriptRoot "executar_relatorio_21h.bat"

$Action = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$BatPath`"" -WorkingDirectory $RepoDir
$Trigger = New-ScheduledTaskTrigger -Daily -At "21:00"
$Settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$Principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger $Trigger `
    -Settings $Settings `
    -Principal $Principal `
    -Description "Exibe relatorio diario do projeto vod-gaming-editor as 21h e pergunta antes de subir para o GitHub." `
    -Force | Out-Null

Write-Host "Tarefa '$TaskName' agendada com sucesso para todo dia as 21:00!"
Get-ScheduledTask -TaskName $TaskName | Select-Object TaskName, State
