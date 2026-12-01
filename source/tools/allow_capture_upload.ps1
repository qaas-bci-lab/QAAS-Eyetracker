# This helper is invoked explicitly by the packaged processor's LAN button.
# It does not change network categories or Windows Firewall default policies.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidateNotNullOrEmpty()][string]$Program,
    [switch]$CheckOnly
)

Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$OutputEncoding = [Console]::OutputEncoding
$ruleGroup = 'QAAS-Eyetracker Capture Upload'

function Test-OwnedRule {
    param($Rule, [string]$Exe, [string]$Protocol, [int]$Port)
    if ($null -eq $Rule) { return $false }
    $application = $Rule | Get-NetFirewallApplicationFilter -ErrorAction Stop
    $portFilter = $Rule | Get-NetFirewallPortFilter -ErrorAction Stop
    $address = $Rule | Get-NetFirewallAddressFilter -ErrorAction Stop
    $remote = @($address.RemoteAddress)
    $localSubnet = ($remote.Count -eq 1 -and $remote[0] -eq 'LocalSubnet') -or (
        $remote.Count -eq 2 -and $remote -contains 'LocalSubnet4' -and $remote -contains 'LocalSubnet6')
    $protocolMatches = "$($portFilter.Protocol)" -eq $Protocol -or (
        $Protocol -eq 'TCP' -and "$($portFilter.Protocol)" -eq '6') -or (
        $Protocol -eq 'UDP' -and "$($portFilter.Protocol)" -eq '17')
    return "$($Rule.Group)" -eq $ruleGroup -and "$($Rule.Enabled)" -eq 'True' -and (
        "$($Rule.Profile)" -eq 'Private') -and "$($Rule.Direction)" -eq 'Inbound' -and (
        "$($Rule.Action)" -eq 'Allow') -and "$($Rule.EdgeTraversalPolicy)" -eq 'Block' -and (
        "$($application.Program)" -ieq $Exe) -and $protocolMatches -and (
        @($portFilter.LocalPort).Count -eq 1) -and "$($portFilter.LocalPort)" -eq "$Port" -and $localSubnet
}

try {
    if (-not [System.IO.Path]::IsPathRooted($Program)) { throw 'Program must be an absolute installed EXE path.' }
    $file = Get-Item -LiteralPath $Program -ErrorAction Stop
    if ($file.PSIsContainer -or $file.Name -ine 'QAAS-Eyetracker Processor.exe') {
        throw 'Only the installed QAAS-Eyetracker Processor.exe may be authorized; Python and other programs are not supported.'
    }
    $exe = $file.FullName
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try { $bytes = $sha.ComputeHash([System.Text.Encoding]::UTF8.GetBytes($exe.ToUpperInvariant())) }
    finally { $sha.Dispose() }
    $pathId = ([System.BitConverter]::ToString($bytes)).Replace('-', '').Substring(0, 16).ToLowerInvariant()
    $definitions = @(
        @{ Name = "QAAS-Eyetracker-Upload-$pathId-TCP"; Protocol = 'TCP'; Port = 45872 },
        @{ Name = "QAAS-Eyetracker-Upload-$pathId-UDP"; Protocol = 'UDP'; Port = 45871 }
    )
    Import-Module NetSecurity -ErrorAction Stop
    if (-not $CheckOnly) {
        $principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
        if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
            throw 'Administrator authorization is required. Use the Allow LAN receiving button and approve Windows UAC.'
        }
        # Read and validate all existing owned rules before changing either one.
        $existing = @(Get-NetFirewallRule -PolicyStore PersistentStore -ErrorAction Stop)
        foreach ($definition in $definitions) {
            $rule = @($existing | Where-Object { $_.Name -eq $definition.Name })
            if ($rule.Count -gt 1) { throw 'Duplicate owned firewall rule names.' }
            if ($rule.Count -eq 1) {
                $application = $rule[0] | Get-NetFirewallApplicationFilter -ErrorAction Stop
                if ($rule[0].Group -ne $ruleGroup -or $application.Program -ine $exe) {
                    throw 'A conflicting rule already uses this name; no unrelated rule will be changed.'
                }
            }
        }
        foreach ($definition in $definitions) {
            $arguments = @{
                Name = $definition.Name; PolicyStore = 'PersistentStore'; Program = $exe
                Direction = 'Inbound'; Action = 'Allow'; Enabled = 'True'; Profile = 'Private'
                Protocol = $definition.Protocol; LocalPort = $definition.Port
                RemoteAddress = 'LocalSubnet'; EdgeTraversalPolicy = 'Block'; ErrorAction = 'Stop'
            }
            if (@($existing | Where-Object { $_.Name -eq $definition.Name }).Count -eq 1) {
                Set-NetFirewallRule @arguments | Out-Null
            } else {
                New-NetFirewallRule @arguments -Group $ruleGroup -DisplayName (
                    "QAAS-Eyetracker tablet upload $($definition.Protocol) $($definition.Port) [Private LAN]") | Out-Null
            }
        }
    }
    # Verify the effective store too: do not report success when organization
    # policy prevents the local application rules from taking effect.
    $active = @(Get-NetFirewallRule -PolicyStore ActiveStore -ErrorAction Stop)
    $authorized = $true
    foreach ($definition in $definitions) {
        $matches = @($active | Where-Object { $_.Name -eq $definition.Name })
        if ($matches.Count -ne 1 -or -not (Test-OwnedRule $matches[0] $exe $definition.Protocol $definition.Port)) {
            $authorized = $false
        }
    }
    if (-not $CheckOnly -and -not $authorized) {
        throw 'The application rules are not effective. Check organization firewall policy with your Windows administrator.'
    }
    [ordered]@{ ok = $true; authorized = $authorized; program = $exe; profile = 'Private';
        remote_address = 'LocalSubnet'; rule_names = @($definitions | ForEach-Object { $_.Name });
        tcp_port = 45872; udp_port = 45871; check_only = [bool]$CheckOnly } | ConvertTo-Json -Compress
    if ($authorized) { exit 0 } else { exit 2 }
} catch {
    [ordered]@{ ok = $false; authorized = $false; error = $_.Exception.Message } | ConvertTo-Json -Compress
    exit 1
}
