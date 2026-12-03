# The agent's start in the player's desktop session (the one-off scheduled task relay.ps1 creates): read the
# arguments relay.ps1 left (and delete them), load BxpAgent.cs (compiled once per version into this folder), run it.
# The token is in agent-args.json, never on a command line.
$ErrorActionPreference = 'Stop'
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$log = Join-Path $dir 'agent.log'
try {
  $argsFile = Join-Path $dir 'agent-args.json'
  $a = Get-Content -Raw $argsFile | ConvertFrom-Json
  Remove-Item $argsFile
  $src = Join-Path $dir 'BxpAgent.cs'
  $sha = [BitConverter]::ToString([Security.Cryptography.SHA1]::Create().ComputeHash([IO.File]::ReadAllBytes($src))).Replace('-', '').Substring(0, 12)
  $dll = Join-Path $dir "BxpAgent-$sha.dll"
  if (-not (Test-Path $dll)) {
    Get-ChildItem $dir -Filter 'BxpAgent-*.dll' -ErrorAction SilentlyContinue | Remove-Item -ErrorAction SilentlyContinue
    Add-Type -ReferencedAssemblies System.Drawing, System.Windows.Forms, System.Web.Extensions -Path $src `
      -OutputAssembly $dll -OutputType Library
  }
  Add-Type -Path $dll
  exit [BxpAgent]::Run([int]$a.port, $a.token, $log, $a.task, [int]$a.max_secs, [int]$a.idle_secs, (Join-Path $dir $a.ready))
} catch {
  Add-Content $log ((Get-Date -Format 'HH:mm:ss.fff') + ' agent.ps1: ' + $_)
  exit 1
}
