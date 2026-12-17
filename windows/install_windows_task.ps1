# 사용법 (PowerShell, 관리자 권한 불필요):
#   cd C:\watcher
#   powershell -ExecutionPolicy Bypass -File .\install_windows_task.ps1 -Topic "ntfy주제이름"
# 제거:
#   powershell -ExecutionPolicy Bypass -File .\install_windows_task.ps1 -Remove
param(
  [string]$Topic = "",
  [string]$TelegramToken = "",
  [string]$TelegramChatId = "",
  [switch]$Remove
)

$TaskName = "NaverStockWatch"

if ($Remove) {
  Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
  Write-Host "작업 '$TaskName' 을 제거했습니다."
  exit 0
}

$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$script = Join-Path $dir "naver_stock_watch.py"
if (-not (Test-Path $script)) { Write-Error "naver_stock_watch.py 가 $dir 에 없습니다."; exit 1 }
if (-not $Topic -and -not $TelegramToken) { Write-Error "-Topic 또는 -TelegramToken 을 지정하세요."; exit 1 }

$py = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source
if (-not $py) { $py = (Get-Command python.exe -ErrorAction SilentlyContinue).Source }
if (-not $py) { Write-Error "Python 을 찾을 수 없습니다. python.org 에서 설치(Add to PATH 체크) 후 다시 실행하세요."; exit 1 }

# 실행용 배치 파일 생성 (환경변수 설정 + 파이썬 실행, 끝날 때까지 대기)
$bat = Join-Path $dir "run_watch.bat"
$lines = @("@echo off", "cd /d `"$dir`"")
if ($Topic)          { $lines += "set NTFY_TOPIC=$Topic" }
if ($TelegramToken)  { $lines += "set TELEGRAM_BOT_TOKEN=$TelegramToken" }
if ($TelegramChatId) { $lines += "set TELEGRAM_CHAT_ID=$TelegramChatId" }
$lines += "start `"`" /wait `"$py`" `"$script`""
Set-Content -Path $bat -Value $lines -Encoding ASCII

$user = "$env:USERDOMAIN\$env:USERNAME"
$wakeQuery = "&lt;QueryList&gt;&lt;Query Id=`"0`" Path=`"System`"&gt;&lt;Select Path=`"System`"&gt;*[System[Provider[@Name='Microsoft-Windows-Power-Troubleshooter'] and EventID=1]]&lt;/Select&gt;&lt;/Query&gt;&lt;/QueryList&gt;"

$xml = @"
<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <Triggers>
    <LogonTrigger><Enabled>true</Enabled><UserId>$user</UserId></LogonTrigger>
    <SessionStateChangeTrigger><Enabled>true</Enabled><StateChange>SessionUnlock</StateChange><UserId>$user</UserId></SessionStateChangeTrigger>
    <EventTrigger><Enabled>true</Enabled><Subscription>$wakeQuery</Subscription></EventTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author"><UserId>$user</UserId><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec><Command>cmd.exe</Command><Arguments>/c `"$bat`"</Arguments><WorkingDirectory>$dir</WorkingDirectory></Exec>
  </Actions>
</Task>
"@

Register-ScheduledTask -TaskName $TaskName -Xml $xml -Force | Out-Null
Start-ScheduledTask -TaskName $TaskName
Write-Host ""
Write-Host "설치 완료: 로그인 / 화면 잠금 해제 / 절전 해제 때 자동 실행됩니다. (이미 실행 중이면 중복 실행 안 함)"
Write-Host "지금 바로 한 번 실행했습니다. 로그: $dir\naver_stock_watch.log"
Write-Host "상태 확인:  Get-ScheduledTask -TaskName $TaskName | Get-ScheduledTaskInfo"
Write-Host "제거:       powershell -ExecutionPolicy Bypass -File .\install_windows_task.ps1 -Remove"
