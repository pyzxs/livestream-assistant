<#
  直播伴侣（webcast_mate）调试端口解锁工具 —— 客户端「线路3 / 线路4」专用
  ---------------------------------------------------------------
  为什么需要它：
    13.4.2 起，伴侣主进程（<版本目录>\resources\app\index.js）在自己启动时会执行一段守卫，
    把命令行里的 --remote-debugging-port / --remote-debugging-address / --remote-debugging-pipe
    全部删掉，之后 appendSwitch/appendArgument 也加不回来。于是端口永远不开，
    客户端线路3 / 线路4 怎么配都连不上（浏览器访问 127.0.0.1:19222 只会 ERR_CONNECTION_REFUSED）。

  这个脚本做什么（改两处，先备份成 index.js.livestream.bak）：
    1. 把那段守卫短路掉（f||(...) 改成 /*LIVESTREAM_DEBUG_UNLOCKED*/!0||(...)）；
    2. 把「文件完整性校验」的退出分支短路掉（,!x.ok)return(...integrityCheck)
       改成 ,!1/*LIVESTREAM_INTEGRITY_OFF*/)），否则伴侣一检测到 index.js 被改过就会弹
       「检测到文件损坏，请重启电脑后，重新安装直播伴侣」然后直接自杀退出。
       这一处和 DouyinBarrageGrab（ape-byte）用的思路一致。

  用法（在 scripts 目录里）：
    companion-cdp-patch.bat              # 默认：解锁 + 重启伴侣 + 验证端口
    companion-cdp-patch.bat status       # 只查看：安装目录、index.js 状态、端口是否在听
    companion-cdp-patch.bat restore      # 还原成原版 index.js（备份必须还在）
    companion-cdp-patch.bat patch -Port 19333 -NoLaunch

  注意：
    1. 需要管理员权限（伴侣进程是提权运行的）；
    2. 改的是抖音的安装文件，属于自担风险的本地改动：伴侣升级会覆盖回去，重跑一次即可；
    3. 还原：restore 模式，或把 index.js.livestream.bak 复制回 index.js；
    4. 不想动伴侣文件时，请改用客户端的「线路1 · 页面 JS Hook」或「线路2 · 网页 WSS 拦截」；
    5. 守卫按代码形状匹配：13.4.2~13.5.x 的变量名是 g，13.6.0 起改成 _，两种都能改。
       以后伴侣再换写法会在「匹配到 0 处」时中止（不会乱改）；遇到这种情况要重新适配脚本。
    6. 本文件必须带 UTF-8 BOM：companion-cdp-patch.bat 调的是 Windows PowerShell 5.1，
       没有 BOM 时中文会被当成 ANSI，脚本会直接语法错误。改这个文件时注意别把 BOM 弄丢。
#>
[CmdletBinding()]
param(
    [ValidateSet('patch', 'restore', 'status')]
    [string]$Mode = 'patch',
    [int]$Port = 19222,
    [string]$InstallRoot = '',
    [string]$MainScript = '',
    [switch]$NoLaunch,
    [switch]$NoKill
)

$ErrorActionPreference = 'Stop'
$script:Latin1 = [System.Text.Encoding]::GetEncoding(28591)
$script:LogEncoding = New-Object System.Text.UTF8Encoding($false)
$script:LogFile = Join-Path $PSScriptRoot 'companion-cdp-patch.log'

# 守卫的原始写法与替换写法（只多一段注释标记 + f 改成 !0）。
# 13.4.2~13.5.x 是 g.forEach((e=>{l.commandLine.removeSwitch(e)}))；
# 13.6.0 把集合变量名从 g 改成 _，其余一行没变。所以不能锁死变量名，按整段形状匹配：
#   f||(()=>{<集合变量>.forEach((e=>{l.commandLine.removeSwitch(e)}));
# 用 [\w$]+ 接住变量名，替换时保留后面整段代码，只把开头的 f|| 改成 /*标记*/!0||。
$script:GuardRx = 'f\|\|(\(\(\)=>\{[\w$]+\.forEach\(\(e=>\{l\.commandLine\.removeSwitch\(e\)\}\)\);)'
$script:GuardPatch = '/*LIVESTREAM_DEBUG_UNLOCKED*/!0||$1'
$script:Marker = 'LIVESTREAM_DEBUG_UNLOCKED'
# 完整性校验点：,!<v>.ok)return(0,<m>.logLaunchProcessError)(<e>.LAUNCH_PROCESS_ERROR_TYPE.integrityCheck)
# 命中后只把条件改成 !1（恒假），后面的 return/quit 就变成死代码，语法保持不变
$script:IntegrityMarker = 'LIVESTREAM_INTEGRITY_OFF'
$script:IntegrityRx = ',![\w$]{1,3}\.ok\)(?=return\(0,[\w$]+\.logLaunchProcessError\)\([\w$]+\.LAUNCH_PROCESS_ERROR_TYPE\.integrityCheck\))'
$script:CompanionExe = '直播伴侣.exe'
$script:LauncherExe = '直播伴侣 Launcher.exe'

function Write-Log {
    param([string]$Message, [string]$Level = 'INFO')
    $line = '[{0}] [{1}] {2}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Level, $Message
    Write-Host $line
    try {
        [System.IO.File]::AppendAllText($script:LogFile, $line + [Environment]::NewLine, $script:LogEncoding)
    } catch {
        # 日志写不了不影响主流程
    }
}

function Read-RawText {
    param([string]$Path)
    return $script:Latin1.GetString([System.IO.File]::ReadAllBytes($Path))
}

function Write-RawText {
    param([string]$Path, [string]$Text)
    # 用 Latin1 逐字节回写：不改动文件编码，其他字节原样保留
    [System.IO.File]::WriteAllBytes($Path, $script:Latin1.GetBytes($Text))
}

function Test-Admin {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Test-CanWrite {
    param([string]$Path)
    if (-not $Path -or -not (Test-Path $Path)) { return $false }
    try {
        $stream = [System.IO.File]::Open($Path, [System.IO.FileMode]::Open, [System.IO.FileAccess]::ReadWrite, [System.IO.FileShare]::None)
        $stream.Close()
        return $true
    } catch {
        return $false
    }
}

function Get-InstallRoot {
    if ($InstallRoot) {
        if (Test-Path $InstallRoot) { return (Resolve-Path $InstallRoot).Path }
        throw "指定的安装目录不存在：$InstallRoot"
    }
    $override = [Environment]::GetEnvironmentVariable('LIVESTREAM_COMPANION_PATH')
    if ($override) {
        if (Test-Path $override -PathType Leaf) { return (Split-Path $override -Parent) }
        if (Test-Path $override -PathType Container) { return (Resolve-Path $override).Path }
    }
    $keys = @(
        'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*',
        'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*',
        'HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*'
    )
    foreach ($key in $keys) {
        $items = Get-ItemProperty $key -ErrorAction SilentlyContinue |
            Where-Object { $_.DisplayName -like '*直播伴侣*' -and $_.InstallLocation }
        foreach ($item in $items) {
            $location = $item.InstallLocation.TrimEnd('\')
            if (Test-Path $location) { return $location }
        }
    }
    $programFiles = $env:ProgramFiles
    $programFilesX86 = [Environment]::GetEnvironmentVariable('ProgramFiles(x86)')
    $common = @(
        (Join-Path $programFiles 'webcast_mate'),
        (Join-Path $programFiles '直播伴侣'),
        (Join-Path $programFilesX86 'webcast_mate'),
        (Join-Path $env:LOCALAPPDATA 'Programs\webcast_mate')
    )
    foreach ($path in $common) {
        if ($path -and (Test-Path $path)) { return $path }
    }
    throw '没找到直播伴侣的安装目录：请用 -InstallRoot 指定，或设置环境变量 LIVESTREAM_COMPANION_PATH'
}

function Get-VersionDirs {
    param([string]$Root)
    $dirs = @()
    try {
        $dirs = @(Get-ChildItem -LiteralPath $Root -Directory -ErrorAction Stop)
    } catch {
        return @()
    }
    $preferred = ''
    $configPath = Join-Path $Root 'launcher_config.json'
    if (Test-Path $configPath) {
        try {
            $preferred = (Get-Content -LiteralPath $configPath -Raw | ConvertFrom-Json).cur_path
        } catch {
            $preferred = ''
        }
    }
    if ($preferred) {
        $hit = @($dirs | Where-Object { $_.Name -eq $preferred })
        if ($hit.Count -gt 0) {
            return $hit + @($dirs | Where-Object { $_.Name -ne $preferred })
        }
    }
    return @($dirs | Sort-Object LastWriteTime -Descending)
}

function Get-AppInfo {
    param([string]$Root)
    # 客户端一键解锁时直接把 index.js 路径传进来：不依赖安装根布局（版本目录 / 绿色版都能改）
    if ($script:ScriptOverride) {
        $verDir = [System.IO.Path]::GetDirectoryName([System.IO.Path]::GetDirectoryName([System.IO.Path]::GetDirectoryName($script:ScriptOverride)))
        return [pscustomobject]@{
            Version = [System.IO.Path]::GetFileName($verDir.TrimEnd('\'))
            Exe     = (Join-Path $verDir $script:CompanionExe)
            Dir     = $verDir
            Script  = $script:ScriptOverride
        }
    }
    foreach ($dir in @(Get-VersionDirs $Root)) {
        $exe = Join-Path $dir.FullName $script:CompanionExe
        $appScript = Join-Path $dir.FullName 'resources\app\index.js'
        if (Test-Path $exe) {
            $scriptPath = ''
            if (Test-Path $appScript) { $scriptPath = $appScript }
            return [pscustomobject]@{
                Version = $dir.Name
                Exe     = $exe
                Dir     = $dir.FullName
                Script  = $scriptPath
            }
        }
    }
    $launcher = Join-Path $Root $script:LauncherExe
    if (Test-Path $launcher) {
        return [pscustomobject]@{ Version = '(launcher)'; Exe = $launcher; Dir = $Root; Script = '' }
    }
    throw "安装目录里没有 $($script:CompanionExe)：$Root"
}

function Get-GuardState {
    param([string]$ScriptPath)
    if (-not $ScriptPath -or -not (Test-Path $ScriptPath)) { return 'missing' }
    $text = Read-RawText $ScriptPath
    if ($text.Contains($script:Marker)) { return 'unlocked' }
    if ($text.Contains('remote-debugging-pipe') -and $text.Contains('removeSwitch')) { return 'locked' }
    return 'unknown'
}

function Get-IntegrityState {
    param([string]$ScriptPath)
    if (-not $ScriptPath -or -not (Test-Path $ScriptPath)) { return 'missing' }
    $text = Read-RawText $ScriptPath
    if ($text.Contains($script:IntegrityMarker)) { return 'off' }
    if ([regex]::IsMatch($text, $script:IntegrityRx)) { return 'on' }
    return 'unknown'
}

function Get-PortJson {
    param([int]$TargetPort)
    $url = "http://127.0.0.1:$TargetPort/json/version"
    $client = New-Object System.Net.WebClient
    try {
        $client.Proxy = $null
        $data = $client.DownloadString($url)
        return $data.Trim()
    } catch {
        return $null
    } finally {
        $client.Dispose()
    }
}

function Stop-Companion {
    param([string]$Exe)
    $names = @($script:CompanionExe, $script:LauncherExe)
    foreach ($name in $names) {
        # taskkill 失败（本来就没在运行 / 没权限）不能让整个解锁中止：后面写文件才是正事
        try {
            & taskkill.exe /f /im $name 2>&1 | Out-Null
        } catch {
            Write-Log ("结束进程 {0} 失败：{1}" -f $name, $_.Exception.Message) 'WARN'
        }
    }
    $processName = [System.IO.Path]::GetFileNameWithoutExtension($script:CompanionExe)
    for ($i = 0; $i -lt 20; $i++) {
        $left = @(Get-Process -Name $processName -ErrorAction SilentlyContinue)
        if ($left.Count -eq 0) { break }
        Start-Sleep -Milliseconds 300
    }
    if ($left.Count -eq 0) {
        Write-Log '已结束正在运行的直播伴侣进程（含托盘）'
    } else {
        Write-Log ("还有 {0} 个直播伴侣进程没结束：请先从托盘完全退出伴侣再重试" -f $left.Count) 'WARN'
    }
}

function Start-Companion {
    param([string]$Exe, [int]$TargetPort)
    $arguments = @("--remote-debugging-port=$TargetPort", '--remote-allow-origins=*')
    Write-Log ('启动："{0}" {1}' -f $Exe, ($arguments -join ' '))
    Start-Process -FilePath $Exe -ArgumentList $arguments -WorkingDirectory (Split-Path $Exe -Parent) | Out-Null
}

function Wait-Port {
    param([int]$TargetPort, [int]$Seconds = 30)
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        $body = Get-PortJson -TargetPort $TargetPort
        if ($body) { return $body }
        Start-Sleep -Milliseconds 700
    }
    return $null
}

# ── 主流程 ──
Write-Log '======== 直播伴侣调试端口工具 ========'
Write-Log ("模式={0} 端口={1} 管理员={2}" -f $Mode, $Port, (Test-Admin))

if ($MainScript) {
    if (-not (Test-Path -LiteralPath $MainScript)) { throw "指定的主进程脚本不存在：$MainScript" }
    $script:ScriptOverride = (Resolve-Path -LiteralPath $MainScript).Path
    $root = [System.IO.Path]::GetDirectoryName([System.IO.Path]::GetDirectoryName([System.IO.Path]::GetDirectoryName([System.IO.Path]::GetDirectoryName($script:ScriptOverride))))
} else {
    $script:ScriptOverride = ''
    $root = Get-InstallRoot
}
$info = Get-AppInfo -Root $root
$state = Get-GuardState -ScriptPath $info.Script
$istate = Get-IntegrityState -ScriptPath $info.Script
Write-Log ("安装目录：{0}" -f $root)
Write-Log ("版本目录：{0}" -f $info.Version)
Write-Log ("可执行文：{0}" -f $info.Exe)
if ($info.Script) {
    Write-Log ("主进程脚本：{0}" -f $info.Script)
} else {
    Write-Log '主进程脚本：没找到 resources\app\index.js'
}
Write-Log ("调试开关状态：{0}" -f $state)
Write-Log ("完整性校验：{0}" -f $istate)

if ($Mode -eq 'status') {
    $live = Get-PortJson -TargetPort $Port
    if ($live) {
        Write-Log ("端口 {0} 已经在返回 CDP 信息：{1}" -f $Port, $live)
    } else {
        Write-Log ("端口 {0} 现在没有响应（连不上）" -f $Port) 'WARN'
    }
    if ($state -eq 'locked') {
        Write-Log '这版伴侣会删掉调试开关：线路3/线路4 要先跑 patch，或改用线路1/线路2' 'WARN'
    }
    if ($state -eq 'unlocked' -and $istate -eq 'on') {
        Write-Log '调试开关解锁了，但完整性校验还开着：伴侣启动会弹「检测到文件损坏」并退出，需要再跑一次 patch' 'WARN'
    }
    return
}

if (-not (Test-Admin)) {
    # 绿色版 / 自己装的目录当前用户就能写，不必提权；否则必须走 bat 的提权分支
    if (-not (Test-CanWrite $info.Script)) {
        throw '需要管理员权限：伴侣装在受保护目录（且进程是提权运行的），请用配套的 companion-cdp-patch.bat 运行（它会自动提权）'
    }
    if (-not $NoKill) {
        Write-Log '当前不是管理员：结束伴侣进程可能失败，建议改用 companion-cdp-patch.bat（会自动提权）' 'WARN'
    }
}

if ($Mode -eq 'restore') {
    $backup = "$($info.Script).livestream.bak"
    if (-not (Test-Path $backup)) { throw "没有备份文件：$backup（没打过补丁，或备份已被删除）" }
    if (-not $NoKill) { Stop-Companion -Exe $info.Exe }
    Copy-Item -LiteralPath $backup -Destination $info.Script -Force
    $state = Get-GuardState -ScriptPath $info.Script
    $istate = Get-IntegrityState -ScriptPath $info.Script
    Write-Log ("已还原原版 index.js，调试开关状态：{0}，完整性校验：{1}" -f $state, $istate)
    Write-Log '想再解锁就跑：companion-cdp-patch.bat'
    if (-not $NoLaunch) { Start-Companion -Exe $info.Exe -TargetPort $Port }
    return
}

# patch
if ($state -eq 'missing') {
    throw "没有找到 resources\app\index.js：$($info.Script)（伴侣可能换了打包方式，无法自动解锁）"
}
if ($state -eq 'unknown') {
    throw '没在 index.js 里认出那段守卫（伴侣版本可能换了实现）。请改用线路1/线路2，或让开发者适配这段脚本'
}

$text = Read-RawText $info.Script
$patched = $text
$changed = $false
$notes = @()

if ($state -eq 'unlocked') {
    Write-Log '调试开关那段守卫已经是解锁状态，跳过'
} else {
    $count = ([regex]::Matches($text, $script:GuardRx)).Count
    if ($count -ne 1) {
        throw ("守卫匹配到 {0} 处（应为 1 处），为了安全不做自动修改" -f $count)
    }
    $patched = [regex]::Replace($patched, $script:GuardRx, $script:GuardPatch)
    $changed = $true
    $notes += '调试开关守卫已短路（--remote-debugging-port 不再被删）'
}

switch ($istate) {
    'off' {
        Write-Log '完整性校验已经是关闭状态，跳过'
    }
    'on' {
        $hits = ([regex]::Matches($patched, $script:IntegrityRx)).Count
        if ($hits -ne 1) {
            throw ("完整性校验点匹配到 {0} 处（应为 1 处），为了安全不做自动修改" -f $hits)
        }
        $patched = [regex]::Replace($patched, $script:IntegrityRx, ',!1/*' + $script:IntegrityMarker + '*/)')
        $changed = $true
        $notes += '文件完整性校验已关闭（改过 index.js 也不会弹「检测到文件损坏」）'
    }
    default {
        Write-Log '没认出完整性校验点：这一处没有处理。若伴侣提示「检测到文件损坏」，请跑 restore 再反馈' 'WARN'
    }
}

if (-not $changed) {
    Write-Log '两处都已经是目标状态，index.js 没有改动'
} else {
    $backup = "$($info.Script).livestream.bak"
    if (-not (Test-Path $backup)) {
        Copy-Item -LiteralPath $info.Script -Destination $backup -Force
        Write-Log ("已备份原文件：{0}" -f $backup)
    } else {
        Write-Log ("已存在备份，保留最早的版本：{0}" -f $backup)
    }
    if (-not $NoKill) { Stop-Companion -Exe $info.Exe }
    Write-RawText -Path $info.Script -Text $patched
    $check = Read-RawText $info.Script
    if (-not $check.Contains($script:Marker)) { throw '写入后没找到解锁标记：补丁没有生效' }
    if ([regex]::IsMatch($check, $script:GuardRx)) { throw '写入后原守卫还在：补丁没有生效' }
    Write-Log ("补丁完成：{0} 字节 → {1} 字节" -f $text.Length, $check.Length)
    foreach ($note in $notes) { Write-Log ('  · ' + $note) }
    Write-Log '想还原随时跑：companion-cdp-patch.bat restore'
}

if (-not $NoLaunch) {
    Start-Companion -Exe $info.Exe -TargetPort $Port
    $live = Wait-Port -TargetPort $Port -Seconds 30
    if ($live) {
        Write-Log ("调试端口 {0} 已就绪：{1}" -f $Port, $live) 'OK'
        Write-Log '现在把客户端「通信方式」选成线路4（或线路3），保存后开始采集'
    } else {
        Write-Log ("30 秒内没等到端口 {0}：浏览器打开 http://127.0.0.1:{0}/json/version 看一眼，或看上面的日志" -f $Port) 'ERROR'
    }
}
