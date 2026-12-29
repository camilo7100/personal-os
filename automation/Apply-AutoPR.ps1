<#
  Lleva los cambios de un PR de la versión pública (personal-os) a tu carpeta real de PERSONAL_OS, que tiene OTRO historial de Git.
  No toca tu rama actual: prueba en seco, respalda la base de datos y aplica en una rama nueva. Si algo no aplica, no cambia nada.

  Uso (PowerShell, desde cualquier carpeta):
    curl.exe -L -o $env:TEMP\pr.diff https://github.com/<usuario>/personal-os/pull/<n>.diff
    powershell -ExecutionPolicy Bypass -File automation\Apply-AutoPR.ps1 -Repo C:\Users\<usuario>\Documents\GitHub\PERSONAL_OS -Patch $env:TEMP\pr.diff
  Opciones:
    -Branch auto-pr1     nombre de la rama nueva
    -Python <ruta>       python con el que se corren las pruebas al final (por defecto el del entorno 'pos' si existe)
    -Reject              si algún archivo no aplica: aplica lo que sí encaja y deja <archivo>.rej con lo que no (para revisarlo con Claude)
  Deshacer: lo imprime al final (volver a tu rama y borrar la rama nueva; la copia de la base queda en data\).
#>
param(
  [Parameter(Mandatory = $true)][string]$Repo,
  [Parameter(Mandatory = $true)][string]$Patch,
  [string]$Branch = 'auto-pr1',
  [string]$Python = '',
  [switch]$Reject
)
$ErrorActionPreference = 'Stop'
function Fail($msg) { Write-Host "`nNO SE CAMBIÓ NADA: $msg" -ForegroundColor Red; exit 1 }

if (-not (Test-Path $Patch)) { Fail "no encuentro el parche $Patch" }
Set-Location $Repo
git rev-parse --is-inside-work-tree *> $null
if ($LASTEXITCODE -ne 0) { Fail "$Repo no es un repositorio de Git" }
if (git status --porcelain) { Fail "tienes cambios sin guardar en Git. Haz commit (o 'git stash') y vuelve a correr esto." }
git show-ref --verify --quiet "refs/heads/$Branch"
if ($LASTEXITCODE -eq 0) { Fail "ya existe la rama '$Branch'. Bórrala ('git branch -D $Branch') o usa -Branch otro-nombre." }
$original = (git rev-parse --abbrev-ref HEAD).Trim()

# 1) La versión pública guarda varios documentos en docs\; tu carpeta puede tenerlos en la raíz: se ajustan las rutas del parche.
$text = Get-Content -Raw -Encoding UTF8 $Patch
foreach ($m in [regex]::Matches($text, '(?m)^diff --git a/docs/([^ ]+) ')) {
  $name = $m.Groups[1].Value
  if (-not (Test-Path "docs\$name") -and (Test-Path $name)) {
    $text = $text.Replace("a/docs/$name", "a/$name").Replace("b/docs/$name", "b/$name")
    "ruta ajustada: docs/$name -> $name"
  }
}
$tmp = Join-Path $env:TEMP "pos-pr-ajustado.diff"
[IO.File]::WriteAllText($tmp, $text, (New-Object Text.UTF8Encoding($false)))

# 2) Prueba en seco del CÓDIGO (contra el índice de Git, que no depende de los finales de línea de Windows).
#    Los documentos (MANUAL, DECISIONS, JOBS…) de la versión pública son distintos a los tuyos: van aparte y son opcionales.
$docs = @('--exclude=MANUAL.md', '--exclude=DECISIONS.md', '--exclude=JOBS.md', '--exclude=README.md', '--exclude=docs/*')
$onlyDocs = @('--include=MANUAL.md', '--include=DECISIONS.md', '--include=JOBS.md', '--include=docs/*')
$mode = $null
foreach ($try in @(@('--cached'), @('--cached', '--ignore-whitespace'))) {
  git apply --check @try @docs $tmp 2>&1 | Out-Null
  if ($LASTEXITCODE -eq 0) { $mode = $try; break }
}
if (-not $mode) {
  Write-Host "`nEstos archivos de código no encajan con tu versión:" -ForegroundColor Yellow
  git apply --check --cached --ignore-whitespace @docs $tmp
  if (-not $Reject) { Fail "corre otra vez con -Reject para aplicar el resto y dejar <archivo>.rej con lo que no encaja (o pásale a Claude la salida de arriba)." }
}
"prueba en seco del código: " + $(if ($mode) { 'todo encaja' } else { 'aplicaré lo que encaja (-Reject)' })

# 3) Respaldo de la base de datos (no está en Git)
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
foreach ($f in @('data\pos.db', 'data\pos.db-wal', 'data\pos.db-shm')) {
  if (Test-Path $f) { Copy-Item $f "$f.antes-$Branch-$stamp"; "respaldo: $f.antes-$Branch-$stamp" }
}

# 4) Rama nueva y aplicación
git switch -c $Branch | Out-Null
if ($mode) {
  git apply @mode @docs $tmp
  git checkout -- .                  # escribe en la carpeta lo que quedó en el índice (con tus finales de línea)
} else {
  git apply --reject --ignore-whitespace @docs $tmp
}
git apply --reject --ignore-whitespace @onlyDocs $tmp 2>&1 | Out-Null   # documentos: lo que encaje; el resto queda en .rej
git add -A -- . ':!*.rej'
git commit -q -m "Aplica cambios del PR público (personal-os) en $Branch"
"cambios aplicados y guardados en la rama '$Branch' (tu rama '$original' sigue igual)"
$rej = Get-ChildItem -Recurse -Filter *.rej -ErrorAction SilentlyContinue
if ($rej) {
  Write-Host "`nPartes que NO encajaron (los .md son solo documentación; un .py o .ps1 sí hay que resolverlo antes de usar la rama):" -ForegroundColor Yellow
  $rej | ForEach-Object { " - $($_.FullName)" }
}

# 5) Pruebas
if (-not $Python) {
  $conda = Join-Path $HOME 'anaconda3\envs\pos\python.exe'
  $Python = if (Test-Path $conda) { $conda } else { 'python' }
}
"`npruebas con $Python ..."
& $Python -m pytest -q scripts\tests
$ok = ($LASTEXITCODE -eq 0)
Write-Host $(if ($ok) { "`nLAS PRUEBAS PASAN." } else { "`nHAY PRUEBAS QUE FALLAN: no la fusiones todavía." }) -ForegroundColor $(if ($ok) { 'Green' } else { 'Red' })

@"

Siguiente paso (cuando estés conforme):
  git switch $original
  git merge $Branch
  powershell -File automation\Register-Jobs.ps1      # registra los jobs nuevos

Deshacer:
  git switch $original
  git branch -D $Branch
  (borra los .rej que hayan quedado, si los hubo)
  powershell -File automation\Register-Jobs.ps1      # si ya los habías registrado: quita los jobs que ya no existen
  (la copia de la base quedó en data\pos.db.antes-$Branch-$stamp; solo hace falta si ya corriste los jobs nuevos)
"@
