param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$PassThruArgs
)

$ErrorActionPreference = "Stop"
$EngineRoot = "C:\Users\Usuario\Downloads\Projetos\editor"
$LocalPython = Join-Path $EngineRoot ".venv\Scripts\python.exe"
$SharedPython = "C:\Users\Usuario\Downloads\Projetos\skills\video-agents\.venv\Scripts\python.exe"
$MainPy = Join-Path $EngineRoot "main.py"

if (Test-Path $LocalPython) {
    $PythonExe = $LocalPython
} elseif (Test-Path $SharedPython) {
    $PythonExe = $SharedPython
} else {
    $SysPy = Get-Command python -ErrorAction SilentlyContinue
    if ($SysPy) {
        $PythonExe = $SysPy.Source
    } else {
        throw "Nenhum ambiente Python (.venv ou PATH) encontrado em $LocalPython ou $SharedPython"
    }
}

Push-Location $EngineRoot
try {
    & $PythonExe $MainPy @PassThruArgs
    exit $LASTEXITCODE
}
finally {
    Pop-Location
}
