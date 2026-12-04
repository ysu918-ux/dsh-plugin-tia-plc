[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$dir = 'C:\Program Files\Siemens\Automation\TIA Help Viewer Service'
"=== 目录内容 ==="
if (Test-Path $dir) {
  Get-ChildItem $dir | Select-Object Mode, Length, LastWriteTime, Name |
    Format-Table -AutoSize | Out-String -Width 200
} else { "目录不存在: $dir" }

"=== 可执行文件 ==="
$exe = Join-Path $dir 'Siemens.Automation.Help.Viewer.Web.Service.exe'
if (Test-Path $exe) {
  $i = Get-Item $exe
  "存在: " + $i.FullName
  "大小: " + [math]::Round($i.Length/1MB,2) + " MB  修改时间: " + $i.LastWriteTime
  "版本: " + $i.VersionInfo.FileVersion
} else { "缺失: $exe" }

"=== 配置（appsettings.json 里的端口/路径）==="
Get-ChildItem $dir -Filter 'appsettings*.json' -ErrorAction SilentlyContinue | ForEach-Object {
  "--- " + $_.Name
  Get-Content $_.FullName -Raw
}

"=== 服务依赖 ==="
$c = Get-CimInstance Win32_Service -Filter "Name='Siemens TIA Help Viewer Service'"
"启动类型原始值: " + $c.StartMode + "  状态: " + $c.State
"依赖: " + ($c.ServicesDependedOn -join ', ')

"=== 帮助文档根目录(HxS/HxV) ==="
$helpRoot = 'D:\Program Files\Siemens\Automation\Portal V21\Help'
if (Test-Path $helpRoot) { "存在: $helpRoot（含 " + (Get-ChildItem $helpRoot -Directory | Measure-Object).Count + " 个语言目录）" }
else { "不存在: $helpRoot" }
