# JARVIS Local - Script de instalación guiado para Windows
#
# AVISO IMPORTANTE: este script se escribió por analogía exacta con
# install.sh (el instalador de Linux) y a partir de los pasos manuales
# documentados en README.md Seccion "Instalacion" -> "Windows".
#
# NO se ha podido ejecutar ni probar en una maquina Windows real durante su creacion
# -- el entorno de desarrollo es Linux, sin maquina Windows ni interprete de
# PowerShell disponibles.
#
# NOTA HONESTA: tampoco install.sh se ejecuto de punta a punta en una
# instalacion real desde cero (habria alterado el entorno de desarrollo) --
# ambos se validaron solo con sintaxis (`bash -n`) y un test de contrato
# (test/test_install_script.py) que verifica forma, no ejecucion real.
#
# Si falla en tu maquina, por favor abre un issue describiendo el error exacto.
#
# Uso: .\install.ps1

$ErrorActionPreference = "Stop"

Write-Host "=========================================="
Write-Host "  JARVIS Local - Instalador guiado (Windows)"
Write-Host "=========================================="

# 1. Version de Python
try {
    $pythonVersionRaw = (python --version) 2>&1
} catch {
    Write-Host "[ERROR] python no encontrado en PATH. Instala Python 3.11+ desde https://www.python.org/downloads/"
    exit 1
}

if ($pythonVersionRaw -match "(\d+)\.(\d+)\.(\d+)") {
    $major = [int]$Matches[1]
    $minor = [int]$Matches[2]
} else {
    Write-Host "[ERROR] No se pudo determinar la version de Python a partir de: $pythonVersionRaw"
    exit 1
}

if ($major -lt 3 -or ($major -eq 3 -and $minor -lt 11)) {
    Write-Host "[ERROR] Se requiere Python 3.11+, encontrado $pythonVersionRaw."
    exit 1
}
Write-Host "[OK] $pythonVersionRaw"

# 2. Entorno virtual
if (-not (Test-Path ".venv")) {
    Write-Host "[1/5] Creando entorno virtual (.venv)..."
    python -m venv .venv
} else {
    Write-Host "[1/5] .venv ya existe, se reutiliza."
}

$venvPython = ".\.venv\Scripts\python.exe"
$venvPip = ".\.venv\Scripts\pip.exe"

# 3. Dependencias de Python (ruta explicita del venv, no depende de que la
#    sesion actual lo tenga "activado")
Write-Host "[2/5] Instalando dependencias de Python (requirements.txt)..."
& $venvPip install --upgrade pip
& $venvPip install -r requirements.txt

# 4. Claude (el cerebro de Jarvis). Solo se avisa: sin API key Jarvis arranca
#    igual con respuestas rapidas, parser y ordenes compuestas.
Write-Host "[3/5] Verificando la API key de Claude..."
if (-not $env:ANTHROPIC_API_KEY -and -not ((Test-Path secrets.yaml) -and (Select-String -Path secrets.yaml -Pattern "api_key" -Quiet))) {
    Write-Host "[AVISO] Sin API key de Claude: ponla en secrets.yaml (anthropic.api_key)"
    Write-Host "        o en ANTHROPIC_API_KEY. Mientras tanto Jarvis no razona ni conversa."
} else {
    Write-Host "[OK] API key de Claude encontrada."
}

Write-Host "[4/5] (sin modelos locales que descargar)"

Write-Host "[5/5] Verificando instalacion..."
& $venvPython -c "import jarvis_local"
if ($LASTEXITCODE -ne 0) {
    # try/catch no detecta un codigo de salida != 0 de un ejecutable nativo
    # (solo excepciones reales de PowerShell) -- por eso se revisa
    # $LASTEXITCODE en vez de envolver esto en try/catch.
    Write-Host "[ERROR] jarvis_local no se pudo importar tras instalar. Revisa los mensajes de arriba."
    exit 1
}
Write-Host "[OK] jarvis_local importado correctamente."
Write-Host ""
Write-Host "=========================================="
Write-Host "  JARVIS Local listo"
Write-Host "=========================================="
Write-Host ""
Write-Host "Para arrancar JARVIS:"
Write-Host '  $env:PYTHONIOENCODING = "utf-8"'
Write-Host "  .\.venv\Scripts\python.exe -m jarvis_local.cli"
