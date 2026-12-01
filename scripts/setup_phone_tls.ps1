[CmdletBinding()]
param(
    [string]$HostIPv4
)

$ErrorActionPreference = "Stop"
$remotePort = 8765
$projectRoot = Split-Path -Parent $PSScriptRoot
$envPath = Join-Path $projectRoot ".env"
$certDirectory = Join-Path $projectRoot ".certs"

if (-not (Test-Path -LiteralPath $envPath -PathType Leaf)) {
    throw "Create the project .env file before setting up phone access."
}
if ($PSVersionTable.PSVersion.Major -lt 7) {
    throw "PowerShell 7 or newer is required to generate the local TLS files."
}
if (Test-Path -LiteralPath $certDirectory) {
    throw "The .certs folder already exists. Review it before running setup again."
}

if (-not $HostIPv4) {
    $interfaces = @(
        [System.Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces() |
            Where-Object {
                $_.OperationalStatus -eq [System.Net.NetworkInformation.OperationalStatus]::Up -and
                $_.NetworkInterfaceType -notin @(
                    [System.Net.NetworkInformation.NetworkInterfaceType]::Loopback,
                    [System.Net.NetworkInformation.NetworkInterfaceType]::Tunnel
                )
            }
    )
    $addresses = @(
        $interfaces |
            ForEach-Object { $_.GetIPProperties().UnicastAddresses } |
            Where-Object {
                $_.Address.AddressFamily -eq [System.Net.Sockets.AddressFamily]::InterNetwork -and
                -not [System.Net.IPAddress]::IsLoopback($_.Address) -and
                $_.Address.ToString() -notlike "169.254.*"
            } |
            ForEach-Object { $_.Address.ToString() } |
            Sort-Object -Unique
    )
    if ($addresses.Count -ne 1) {
        throw "Couldn't choose one LAN IPv4 address. Re-run with -HostIPv4 and the PC's Wi-Fi IPv4 address."
    }
    $HostIPv4 = $addresses[0]
}

$parsedAddress = $null
if (-not [System.Net.IPAddress]::TryParse($HostIPv4, [ref]$parsedAddress) -or
    $parsedAddress.AddressFamily -ne [System.Net.Sockets.AddressFamily]::InterNetwork -or
    [System.Net.IPAddress]::IsLoopback($parsedAddress) -or
    $HostIPv4 -like "169.254.*") {
    throw "HostIPv4 must be a usable LAN IPv4 address."
}
$octets = $parsedAddress.GetAddressBytes()
$isPrivateAddress = $octets[0] -eq 10 -or
    ($octets[0] -eq 172 -and $octets[1] -ge 16 -and $octets[1] -le 31) -or
    ($octets[0] -eq 192 -and $octets[1] -eq 168)
if (-not $isPrivateAddress) {
    throw "HostIPv4 must be a private LAN address (10.x, 172.16-31.x, or 192.168.x)."
}

$portSetting = Select-String -LiteralPath $envPath -Pattern '^NOVA_REMOTE_PORT=(\d+)$' | Select-Object -First 1
if ($portSetting) {
    $remotePort = [int]$portSetting.Matches[0].Groups[1].Value
}

$null = New-Item -ItemType Directory -Path $certDirectory
$ca = $null
$serverCertificate = $null
$caRsa = $null
$serverRsa = $null
try {
    $notBefore = (Get-Date).AddMinutes(-5)
    $caRsa = [System.Security.Cryptography.RSA]::Create(3072)
    $serverRsa = [System.Security.Cryptography.RSA]::Create(2048)

    $caRequest = [System.Security.Cryptography.X509Certificates.CertificateRequest]::new(
        "CN=NOVA Phone Companion Local CA",
        $caRsa,
        [System.Security.Cryptography.HashAlgorithmName]::SHA256,
        [System.Security.Cryptography.RSASignaturePadding]::Pkcs1
    )
    $caRequest.CertificateExtensions.Add(
        [System.Security.Cryptography.X509Certificates.X509BasicConstraintsExtension]::new($true, $true, 0, $true)
    )
    $caUsage = [System.Security.Cryptography.X509Certificates.X509KeyUsageFlags]::KeyCertSign -bor
        [System.Security.Cryptography.X509Certificates.X509KeyUsageFlags]::CrlSign -bor
        [System.Security.Cryptography.X509Certificates.X509KeyUsageFlags]::DigitalSignature
    $caRequest.CertificateExtensions.Add(
        [System.Security.Cryptography.X509Certificates.X509KeyUsageExtension]::new($caUsage, $true)
    )
    $ca = $caRequest.CreateSelfSigned($notBefore, (Get-Date).AddYears(5))

    $serverRequest = [System.Security.Cryptography.X509Certificates.CertificateRequest]::new(
        "CN=NOVA Phone Companion",
        $serverRsa,
        [System.Security.Cryptography.HashAlgorithmName]::SHA256,
        [System.Security.Cryptography.RSASignaturePadding]::Pkcs1
    )
    $serverRequest.CertificateExtensions.Add(
        [System.Security.Cryptography.X509Certificates.X509BasicConstraintsExtension]::new($false, $false, 0, $true)
    )
    $serverUsage = [System.Security.Cryptography.X509Certificates.X509KeyUsageFlags]::DigitalSignature -bor
        [System.Security.Cryptography.X509Certificates.X509KeyUsageFlags]::KeyEncipherment
    $serverRequest.CertificateExtensions.Add(
        [System.Security.Cryptography.X509Certificates.X509KeyUsageExtension]::new($serverUsage, $true)
    )
    $sanBuilder = [System.Security.Cryptography.X509Certificates.SubjectAlternativeNameBuilder]::new()
    $sanBuilder.AddIpAddress($parsedAddress)
    $serverRequest.CertificateExtensions.Add($sanBuilder.Build())
    $ekuOids = [System.Security.Cryptography.OidCollection]::new()
    $null = $ekuOids.Add([System.Security.Cryptography.Oid]::new("1.3.6.1.5.5.7.3.1"))
    $serverRequest.CertificateExtensions.Add(
        [System.Security.Cryptography.X509Certificates.X509EnhancedKeyUsageExtension]::new($ekuOids, $true)
    )

    $serial = New-Object byte[] 16
    [System.Security.Cryptography.RandomNumberGenerator]::Fill($serial)
    $serial[0] = $serial[0] -band 0x7f
    $publicServerCertificate = $serverRequest.Create(
        $ca,
        $notBefore,
        (Get-Date).AddYears(1),
        $serial
    )
    $serverCertificate = [System.Security.Cryptography.X509Certificates.RSACertificateExtensions]::CopyWithPrivateKey(
        $publicServerCertificate,
        $serverRsa
    )
    $publicServerCertificate.Dispose()

    $certificatePath = Join-Path $certDirectory "server-cert.pem"
    $keyPath = Join-Path $certDirectory "server-key.pem"
    $phoneCaPath = Join-Path $certDirectory "phone-root.cer"

    [System.IO.File]::WriteAllText(
        $certificatePath,
        $serverCertificate.ExportCertificatePem(),
        [System.Text.Encoding]::ASCII
    )
    [System.IO.File]::WriteAllText(
        $keyPath,
        $serverRsa.ExportPkcs8PrivateKeyPem(),
        [System.Text.Encoding]::ASCII
    )
    [System.IO.File]::WriteAllBytes(
        $phoneCaPath,
        $ca.Export([System.Security.Cryptography.X509Certificates.X509ContentType]::Cert)
    )

    $keyAcl = New-Object System.Security.AccessControl.FileSecurity
    $keyAcl.SetAccessRuleProtection($true, $false)
    $currentUser = [System.Security.Principal.WindowsIdentity]::GetCurrent().User
    $keyAcl.SetOwner($currentUser)
    $keyRule = [System.Security.AccessControl.FileSystemAccessRule]::new(
        $currentUser,
        [System.Security.AccessControl.FileSystemRights]::FullControl,
        [System.Security.AccessControl.AccessControlType]::Allow
    )
    $keyAcl.AddAccessRule($keyRule)
    Set-Acl -LiteralPath $keyPath -AclObject $keyAcl

    $settings = [ordered]@{
        NOVA_REMOTE_HOST = $HostIPv4
        NOVA_REMOTE_TLS_CERT = $certificatePath
        NOVA_REMOTE_TLS_KEY = $keyPath
    }
    $lines = [System.Collections.Generic.List[string]]::new()
    foreach ($line in Get-Content -LiteralPath $envPath) {
        $lines.Add($line)
    }
    foreach ($name in $settings.Keys) {
        $pattern = "^$([regex]::Escape($name))="
        $index = -1
        for ($i = 0; $i -lt $lines.Count; $i++) {
            if ($lines[$i] -match $pattern) {
                $index = $i
                break
            }
        }
        $settingLine = "$name=$($settings[$name])"
        if ($index -ge 0) {
            $lines[$index] = $settingLine
        }
        else {
            $lines.Add($settingLine)
        }
    }
    Set-Content -LiteralPath $envPath -Value $lines -Encoding utf8
}
catch {
    Remove-Item -LiteralPath $certDirectory -Recurse -Force -ErrorAction SilentlyContinue
    throw
}
finally {
    if ($serverCertificate) { $serverCertificate.Dispose() }
    if ($ca) { $ca.Dispose() }
    if ($serverRsa) { $serverRsa.Dispose() }
    if ($caRsa) { $caRsa.Dispose() }
}

Write-Host "Phone TLS files created and .env configured for $HostIPv4."
Write-Host "Copy $phoneCaPath to the Pixel and install it as a CA certificate."
Write-Host "Keep $keyPath private; it is restricted to your Windows user."
Write-Host "Restart NOVA, run /server start, and open https://${HostIPv4}:$remotePort on the phone."
