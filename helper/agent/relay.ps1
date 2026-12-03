# The ssh end of the job agent (helper/agent.py sends this as -EncodedCommand, with __ARGS__ filled in; the agent's
# files were copied into %USERPROFILE%\<work>\bxp-agent just before). It runs in session 0, which cannot see the
# desktop, so it:
#  1. leaves the arguments for agent.ps1 (port, token, ...) in bxp-agent\agent-args.json,
#  2. starts agent.ps1 in the player's desktop session as a one-off interactive scheduled task,
#  3. waits for the agent's ready file (it listens on 127.0.0.1:<port>), deletes the task, prints BXPR (or, when the
#     agent's bind was refused, BXPB + the agent's 'bind-refused ...' line, and exits: the client tries another port),
#  4. keeps this ssh session (and with it the client's port forward) open until the agent exits.
# stdin is not used: Windows OpenSSH runs this under its default shell (PowerShell), which swallows stdin.
$ErrorActionPreference = 'Stop'; $ProgressPreference = 'SilentlyContinue'
$a = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('__ARGS__')) | ConvertFrom-Json
if ($a.work -notmatch '^[A-Za-z0-9._-]+$' -or $a.task -notmatch '^[A-Za-z0-9_-]+$') { throw 'bad work folder or task name' }
$dir = Join-Path $env:USERPROFILE ($a.work + '\bxp-agent')
$ready = 'ready-' + $a.port + '.txt'
Remove-Item (Join-Path $dir $ready) -ErrorAction SilentlyContinue
@{ port = $a.port; token = $a.token; task = $a.task; max_secs = $a.max_secs; idle_secs = $a.idle_secs; ready = $ready } |
  ConvertTo-Json | Set-Content -Encoding ASCII (Join-Path $dir 'agent-args.json')
function Sch { $ErrorActionPreference = 'Continue'; & schtasks.exe @args 2>&1 | Out-Null }  # stderr never stops us
$task = $a.task
try {
  if ($a.inline) {  # tests only: the agent in this session (no desktop), no scheduled task
    Start-Process powershell -WindowStyle Hidden -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', (Join-Path $dir 'agent.ps1'))
  } else {
    $tr = 'conhost.exe --headless powershell -NoProfile -ExecutionPolicy Bypass -File %USERPROFILE%\' + $a.work + '\bxp-agent\agent.ps1'
    Sch /create /tn $task /tr $tr /sc once /st 23:59 /it /f
    Sch /run /tn $task
  }
  $t0 = Get-Date; $rp = Join-Path $dir $ready
  while (-not (Test-Path $rp)) {
    if (((Get-Date) - $t0).TotalSeconds -gt 45) { throw 'the agent did not start within 45 s (see bxp-agent\agent.log)' }
    Start-Sleep -Milliseconds 50
  }
  Start-Sleep -Milliseconds 20
  $content = (Get-Content $rp -Raw).Trim()
  Remove-Item $rp -ErrorAction SilentlyContinue
  if ($content.StartsWith('bind-refused')) {  # the port is reserved or taken: BXPB tells the client to try another
    [Console]::Out.Write('BXPB' + $content); [Console]::Out.Flush()
    exit 0
  }
  $agentPid = [int](($content -split ' ')[0])
  if (-not $a.inline) { Sch /delete /tn $task /f }
  [Console]::Out.Write('BXPR'); [Console]::Out.Flush()
  $p = Get-Process -Id $agentPid -ErrorAction SilentlyContinue
  if ($p) { $p.WaitForExit() }
} finally {
  if (-not $a.inline) { Sch /delete /tn $task /f }
}
