[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$ErrorActionPreference = 'SilentlyContinue'
$loop = 'Loopback Pseudo-Interface 1'
$ips = Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -notlike '127.*' }
$out = foreach ($a in Get-NetAdapter) {
    if ($a.InterfaceAlias -eq $loop) { continue }
    $mine = @($ips | Where-Object { $_.InterfaceIndex -eq $a.ifIndex })
    $dhcpRaw = (Get-NetIPInterface -InterfaceIndex $a.ifIndex -AddressFamily IPv4).Dhcp
    $dns = @((Get-DnsClientServerAddress -InterfaceIndex $a.ifIndex -AddressFamily IPv4).ServerAddresses)
    $gw = @((Get-NetRoute -InterfaceIndex $a.ifIndex -AddressFamily IPv4 -DestinationPrefix '0.0.0.0/0').NextHop)
    [pscustomobject]@{
        name   = $a.InterfaceAlias
        desc   = $a.InterfaceDescription
        index  = [int]$a.ifIndex
        status = [string]$a.Status
        dhcp   = ($dhcpRaw -eq 'Enabled')
        addrs  = @($mine | ForEach-Object { "$($_.IPAddress)/$($_.PrefixLength)" })
        gw     = @($gw | Where-Object { $_ })
        dns    = @($dns | Where-Object { $_ })
    }
}
ConvertTo-Json -InputObject @($out) -Depth 6
