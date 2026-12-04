[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
# 修复：把 Siemens TIA Help Viewer Service 从 Disabled 改回 Manual 并启动
# 需要一个管理员权限的 PowerShell（当前会话已提权则直接跑）
$name = 'Siemens TIA Help Viewer Service'
$before = (Get-CimInstance Win32_Service -Filter ("Name='" + $name + "'")).StartMode
"改前启动类型: $before"

sc.exe config "$name" start= demand | Out-Null
sc.exe start  "$name" | Out-Null
Start-Sleep -Seconds 3

$svc  = Get-Service -Name $name
$cim  = Get-CimInstance Win32_Service -Filter ("Name='" + $name + "'")
"改后启动类型: " + $cim.StartMode + "   状态: " + $svc.Status + "   PID: " + $cim.ProcessId

$listen = Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue |
          Where-Object { $_.OwningProcess -eq $cim.ProcessId } |
          Select-Object LocalAddress, LocalPort
if ($listen) { "监听端口: " + (($listen | ForEach-Object { $_.LocalAddress + ':' + $_.LocalPort }) -join ', ') }
else { "（尚无监听端口，服务可能仍在初始化）" }

"回滚命令: sc.exe config ""$name"" start= disabled"
