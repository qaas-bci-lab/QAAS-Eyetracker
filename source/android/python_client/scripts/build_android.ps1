param(
    [string]$Task = ':app:assembleDebug',
    [string]$JavaHome,
    [string]$AndroidSdk,
    [string]$GradleBin
)
$ErrorActionPreference = 'Stop'
$projectRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$packagingRoot = Join-Path $projectRoot '.packaging'
if (-not $JavaHome) { $JavaHome = Join-Path $packagingRoot 'toolchains/windows/jdk' }
if (-not (Test-Path -LiteralPath (Join-Path $JavaHome 'bin/java.exe'))) {
    $jdkCandidates = @(Get-ChildItem -LiteralPath $JavaHome -Directory -ErrorAction SilentlyContinue |
        Where-Object { Test-Path -LiteralPath (Join-Path $_.FullName 'bin/java.exe') })
    if ($jdkCandidates.Count -eq 1) { $JavaHome = $jdkCandidates[0].FullName }
}
if (-not $AndroidSdk) { $AndroidSdk = Join-Path $packagingRoot 'toolchains/windows/sdk' }
if (-not $GradleBin) { $GradleBin = Join-Path $packagingRoot 'toolchains/windows/gradle-8.9/bin/gradle.bat' }
foreach ($toolPath in @($projectRoot, $JavaHome, $AndroidSdk, $GradleBin)) {
    $absolutePath = [IO.Path]::GetFullPath($toolPath)
    if ([IO.Path]::GetPathRoot($absolutePath) -ieq 'C:\') {
        throw 'Keep this project, toolchains and build caches outside C:.'
    }
}
foreach ($requiredPath in @((Join-Path $JavaHome 'bin/java.exe'), (Join-Path $AndroidSdk 'platforms/android-35/android.jar'), $GradleBin)) {
    if (-not (Test-Path -LiteralPath $requiredPath -PathType Leaf)) { throw "Missing tool: $requiredPath" }
}
$buildHome = Join-Path $packagingRoot 'public-build/home'
$buildTmp = Join-Path $packagingRoot 'public-build/tmp'
$gradleCache = Join-Path $packagingRoot 'toolchains/windows/gradle-cache'
$androidHome = Join-Path $buildHome '.android'
foreach ($directory in @($buildHome, $buildTmp, $gradleCache, $androidHome)) {
    New-Item -ItemType Directory -Path $directory -Force | Out-Null
}
$env:JAVA_HOME = [IO.Path]::GetFullPath($JavaHome)
$env:ANDROID_HOME = [IO.Path]::GetFullPath($AndroidSdk)
$env:ANDROID_SDK_ROOT = $env:ANDROID_HOME
$env:GRADLE_USER_HOME = $gradleCache
$env:ANDROID_USER_HOME = $androidHome
$env:ANDROID_EMULATOR_HOME = $androidHome
$env:ANDROID_AVD_HOME = Join-Path $androidHome 'avd'
$env:HOME = $buildHome
$env:USERPROFILE = $buildHome
$env:TEMP = $buildTmp
$env:TMP = $buildTmp
$env:JAVA_TOOL_OPTIONS = "-Duser.home=`"$buildHome`" -Djava.io.tmpdir=`"$buildTmp`""
& $GradleBin --no-daemon -p (Join-Path $projectRoot 'native_app') $Task
exit $LASTEXITCODE
