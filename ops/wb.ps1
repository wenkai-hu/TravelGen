param(
  [Parameter(Mandatory=$true, Position=0)][string]$Command,
  [int]$Timeout = 90
)

# 通过阿里云 Workbench CLI 在 TravelGen 服务器上执行一段 bash（以 root 运行）
# 用法： .\ops\wb.ps1 -Command 'hostname; date'
$w = 'C:\Users\sherl\AppData\Local\Programs\workbench\workbench.exe'
$b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($Command))
& $w exec --instance-id 38087208d5b14d5f8519d6dbaaf81599 --region cn-beijing --timeout $Timeout --command "echo $b64 | base64 -d | sudo bash"
