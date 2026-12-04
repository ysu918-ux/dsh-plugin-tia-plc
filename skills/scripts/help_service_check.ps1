[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$pat = 'Help|Siemens|SIMATIC|TIA'
$svcs = Get-Service | Where-Object { $_.Name -match $pat -or $_.DisplayName -match $pat } |
        Select-Object Status, StartType, Name, DisplayName
"=== 服务（Name/DisplayName 命中 Help|Siemens|SIMATIC|TIA） ==="
$svcs | Format-Table -AutoSize | Out-String -Width 200

"=== 目标服务详查 ==="
$names = @(
  'Siemens TIA Help Viewer Service',
  'SiemensTotallyIntegratedAutomationHelpViewerService'
)
foreach ($n in $names) {
  $s = Get-Service -Name $n -ErrorAction SilentlyContinue
  if ($null -eq $s) { "  [缺失] $n" }
  else {
    $c = Get-CimInstance Win32_Service -Filter ("Name='" + $s.Name + "'")
    "  名称      : " + $s.Name
    "  显示名    : " + $s.DisplayName
    "  状态      : " + $s.Status + "   启动类型: " + $s.StartType
    "  可执行    : " + $c.PathName
    "  启动账户  : " + $c.StartName
    "  进程ID    : " + $c.ProcessId
  }
}
