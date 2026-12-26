<#
.SYNOPSIS
  Pull every RDL report of a Power BI Report Server into a local folder, mirroring the server's folders.

.DESCRIPTION
  Read-only: it lists the reports through the server's REST API (api/v2.0/Reports) and downloads each report's
  definition (Reports(<Id>)/Content/$value) as a .rdl file. Nothing is written to the server.

  - Folders on the server become folders under -OutDir; each report becomes <Name>.rdl.
  - Each file is checked: it must be XML whose root is <Report> (an HTML error page answered with 200 is refused).
  - A report that fails is logged and the run goes on; the exit code is 1 when any failed.
  - _manifest.csv in -OutDir lists every report (path, id, modified date, file, size, sha256, status, error).
    A re-run skips a report whose ModifiedDate is unchanged and whose file is still there (-Force downloads all).
  - The listing shows only what the account may see, and downloading a definition needs more than viewing it:
    a 403 on a report, or a total lower than the portal's, is a permission of the account, not a defect here.

.EXAMPLE
  # 1. list only (nothing downloaded): counts and paths, asks for the Windows login
  powershell -ExecutionPolicy Bypass -File D:\sharpsight-superset-devkit\tools\pull-rdls.ps1 -ListOnly

.EXAMPLE
  # 2. pull everything into D:\sharpsight-superset-devkit\RDLS
  powershell -ExecutionPolicy Bypass -File D:\sharpsight-superset-devkit\tools\pull-rdls.ps1

.EXAMPLE
  # also the shared datasets (.rsd) that some reports take their SQL from
  powershell -ExecutionPolicy Bypass -File D:\sharpsight-superset-devkit\tools\pull-rdls.ps1 -IncludeSharedDataSets
#>
[CmdletBinding()]
param(
    [string]$Portal = 'http://10.104.143.61:63110/ReportsPBI_portal-web',
    [string]$OutDir = 'D:\sharpsight-superset-devkit\RDLS',
    [System.Management.Automation.PSCredential]$Credential,
    [switch]$CurrentUser,
    [switch]$ListOnly,
    [switch]$IncludeSharedDataSets,
    [switch]$Force,
    [int]$PageSize = 500
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Net.Http

# ---- the API root: accept the portal URL as copied from the browser (".../browse", a trailing slash...) ----
$root = $Portal.Trim().TrimEnd('/')
$root = $root -replace '/browse(/.*)?$', ''
$api = "$root/api/v2.0"

# ---- who signs in: the given login, the current Windows user, or a prompt ----
$handler = New-Object System.Net.Http.HttpClientHandler
if ($CurrentUser) {
    $handler.UseDefaultCredentials = $true
} else {
    if (-not $Credential) {
        $Credential = Get-Credential -Message "Windows login for $root (DOMAIN\user)"
        if (-not $Credential) { Write-Error 'No login given.'; exit 2 }
    }
    $handler.Credentials = $Credential.GetNetworkCredential()
}
$handler.PreAuthenticate = $true
$client = New-Object System.Net.Http.HttpClient($handler)
$client.Timeout = [TimeSpan]::FromMinutes(5)

$utf8 = New-Object System.Text.UTF8Encoding($false)

# Accept: application/json for the listings only; a definition download asks for anything (*/*), as a browser does.
function Get-Bytes([string]$url, [string]$accept = '*/*') {
    $req = New-Object System.Net.Http.HttpRequestMessage([System.Net.Http.HttpMethod]::Get, $url)
    $req.Headers.Accept.ParseAdd($accept)
    $resp = $client.SendAsync($req).GetAwaiter().GetResult()
    $bytes = $resp.Content.ReadAsByteArrayAsync().GetAwaiter().GetResult()
    return [pscustomobject]@{ Status = [int]$resp.StatusCode; Bytes = $bytes; Type = [string]$resp.Content.Headers.ContentType }
}

# The start of what the server said, for an error line (one line, at most 200 characters).
function Get-Snippet($r) {
    if (-not $r.Bytes -or $r.Bytes.Length -eq 0) { return '' }
    $t = ($utf8.GetString($r.Bytes, 0, [Math]::Min(400, $r.Bytes.Length)) -replace '\s+', ' ').Trim()
    if ($t.Length -gt 200) { $t = $t.Substring(0, 200) + '...' }
    return " -- $t"
}

function Get-Json([string]$url) {
    $r = Get-Bytes $url 'application/json'
    if ($r.Status -ne 200) {
        $hint = if ($r.Status -eq 401) { ' (login refused: check DOMAIN\user and password)' } elseif ($r.Status -eq 403) { ' (this account may not list them)' } else { '' }
        throw "HTTP $($r.Status) on $url$hint$(Get-Snippet $r)"
    }
    # Decoded as UTF-8 by hand: accented names arrive intact whatever charset the server announces.
    return ($utf8.GetString($r.Bytes) | ConvertFrom-Json)
}

# Every item of an OData collection: @odata.nextLink when the server gives one, else $top/$skip pages advanced by
# what each page really held (a server that caps pages below $PageSize is still read to the end). Stops on an empty
# page or when the server ignores $skip (the same first item twice); an item seen twice is kept once.
function Get-All([string]$collection) {
    $items = New-Object System.Collections.Generic.List[object]
    $seen = @{}
    $skip = 0
    $url = "$api/$collection" + '?$top=' + $PageSize + '&$skip=0'
    $firstIds = @{}
    while ($url) {
        $page = Get-Json $url
        $vals = @($page.value)
        if ($vals.Count -eq 0) { break }
        $first = [string]$vals[0].Id
        if ($firstIds.ContainsKey($first)) { break }
        $firstIds[$first] = $true
        foreach ($v in $vals) {
            $key = [string]$v.Id
            if ($seen.ContainsKey($key)) { continue }
            $seen[$key] = $true
            $items.Add($v)
        }
        $next = $page.'@odata.nextLink'
        if ($next) {
            $url = if ($next -match '^https?://') { $next } else { "$api/$next" }
        } else {
            $skip += $vals.Count
            $url = "$api/$collection" + '?$top=' + $PageSize + '&$skip=' + $skip
        }
    }
    return $items
}

# ---- server path -> local file, safe on Windows, never two reports on one file ----
$reserved = '^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])$'
function Get-SafeName([string]$segment) {
    $s = [regex]::Replace($segment, '[<>:"/\\|?*\x00-\x1F]', '_').Trim().TrimEnd('.', ' ')
    if ($s -eq '') { $s = '_' }
    if ($s -match $reserved) { $s = "_$s" }
    return $s
}
$taken = @{}
function Get-TargetFile([string]$serverPath, [string]$id, [string]$ext, [string]$base) {
    $parts = @($serverPath.Trim('/') -split '/' | Where-Object { $_ -ne '' } | ForEach-Object { Get-SafeName $_ })
    if ($parts.Count -eq 0) { $parts = @("_$id") }
    $dir = if ($parts.Count -gt 1) { Join-Path $base ($parts[0..($parts.Count - 2)] -join '\') } else { $base }
    $file = Join-Path $dir ($parts[-1] + $ext)
    if ($taken.ContainsKey($file.ToLowerInvariant())) {
        $file = Join-Path $dir ($parts[-1] + ' (' + $id.Substring(0, [Math]::Min(8, $id.Length)) + ')' + $ext)
    }
    # Beyond Windows' 260-character limit: kept under _long\<id>, its server path in the manifest.
    if ($file.Length -gt 240) { $file = Join-Path (Join-Path $base '_long') ($id + $ext) }
    $taken[$file.ToLowerInvariant()] = $true
    return $file
}

function Get-Sha256([byte[]]$bytes) {
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try { return ([BitConverter]::ToString($sha.ComputeHash($bytes)) -replace '-', '').ToLowerInvariant() } finally { $sha.Dispose() }
}

# The previous run's manifest: what is unchanged is not downloaded again.
$manifestPath = Join-Path $OutDir '_manifest.csv'
$previous = @{}
if ((Test-Path -LiteralPath $manifestPath) -and -not $Force) {
    foreach ($row in (Import-Csv -LiteralPath $manifestPath -Encoding UTF8)) {
        if ($row.Status -eq 'saved' -or $row.Status -eq 'unchanged') { $previous[$row.Id] = $row }
    }
}

# Pull one collection (Reports -> .rdl with root <Report>, DataSets -> .rsd with root <SharedDataSet>).
function Invoke-Pull([string]$collection, [string]$ext, [string]$rootElement, [string]$base) {
    Write-Host "Listing $collection on $api ..."
    $items = @(Get-All $collection)   # @(): one item stays a list, so .Count is right
    Write-Host ("  {0} item(s) listed" -f $items.Count)
    $rows = New-Object System.Collections.Generic.List[object]
    $i = 0
    foreach ($it in ($items | Sort-Object Path)) {
        $i++
        $id = [string]$it.Id
        $path = [string]$it.Path
        $modified = [string]$it.ModifiedDate
        $file = Get-TargetFile $path $id $ext $base
        $row = [ordered]@{ Kind = $collection; Id = $id; Path = $path; Name = [string]$it.Name; ModifiedDate = $modified
                           File = $file; Bytes = ''; Sha256 = ''; SharedDataSets = ''; Status = ''; Error = '' }
        if ($ListOnly) {
            $row.Status = 'listed'
            Write-Host ("  [{0}/{1}] {2}" -f $i, $items.Count, $path)
            $rows.Add([pscustomobject]$row); continue
        }
        $prev = $previous[$id]
        if ($prev -and $prev.ModifiedDate -eq $modified -and (Test-Path -LiteralPath $prev.File)) {
            $row.File = $prev.File; $row.Bytes = $prev.Bytes; $row.Sha256 = $prev.Sha256
            $row.SharedDataSets = $prev.SharedDataSets; $row.Status = 'unchanged'
            $rows.Add([pscustomobject]$row); continue
        }
        try {
            $r = Get-Bytes ("$api/$collection(" + $id + ')/Content/$value')
            if ($r.Status -ne 200) { throw "HTTP $($r.Status)$(Get-Snippet $r)" }
            $xml = New-Object System.Xml.XmlDocument
            $xml.XmlResolver = $null
            try { $xml.Load((New-Object System.IO.MemoryStream(, $r.Bytes))) }
            catch { throw ("not XML (" + $r.Type + "): " + ($utf8.GetString($r.Bytes, 0, [Math]::Min(80, $r.Bytes.Length)) -replace '\s+', ' ')) }
            if ($xml.DocumentElement.LocalName -ne $rootElement) { throw "root <$($xml.DocumentElement.LocalName)>, expected <$rootElement>" }
            $dir = Split-Path -Parent $file
            if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
            [System.IO.File]::WriteAllBytes($file, $r.Bytes)   # byte for byte, as the server holds it
            $row.Bytes = $r.Bytes.Length
            $row.Sha256 = Get-Sha256 $r.Bytes
            $row.SharedDataSets = @($xml.SelectNodes("//*[local-name()='SharedDataSetReference']")).Count
            $row.Status = 'saved'
            Write-Host ("  [{0}/{1}] saved   {2}" -f $i, $items.Count, $path)
        } catch {
            $row.Status = 'failed'
            $row.Error = $_.Exception.Message
            Write-Host ("  [{0}/{1}] FAILED  {2} -- {3}" -f $i, $items.Count, $path, $row.Error) -ForegroundColor Red
        }
        $rows.Add([pscustomobject]$row)
    }
    return $rows
}

if (-not (Test-Path -LiteralPath $OutDir)) { New-Item -ItemType Directory -Path $OutDir -Force | Out-Null }
$all = New-Object System.Collections.Generic.List[object]
try {
    foreach ($r in (Invoke-Pull 'Reports' '.rdl' 'Report' $OutDir)) { $all.Add($r) }
} catch {
    Write-Host ("ERROR: " + $_.Exception.Message) -ForegroundColor Red
    exit 2
}
# The shared datasets are a second pass: if their listing is refused, the reports already saved keep their manifest.
$datasetsError = $null
if ($IncludeSharedDataSets) {
    try {
        foreach ($r in (Invoke-Pull 'DataSets' '.rsd' 'SharedDataSet' (Join-Path $OutDir '_shared-datasets'))) { $all.Add($r) }
    } catch {
        $datasetsError = $_.Exception.Message
        Write-Host ("ERROR (shared datasets): " + $datasetsError) -ForegroundColor Red
    }
}

if (-not $ListOnly) { $all | Export-Csv -LiteralPath $manifestPath -NoTypeInformation -Encoding UTF8 }

# ---- summary ----
$reports = @($all | Where-Object { $_.Kind -eq 'Reports' })
$failed = @($all | Where-Object { $_.Status -eq 'failed' })
Write-Host ''
Write-Host ("Server      : {0}" -f $root)
Write-Host ("Reports     : {0} listed" -f $reports.Count)
if ($reports.Count -eq 0) {
    Write-Host 'WARNING: no report listed. The login was accepted but this account sees no report: check its rights on the portal.' -ForegroundColor Yellow
    exit 1
}
if ($ListOnly) {
    Write-Host 'List only: nothing downloaded.'
    exit 0
}
foreach ($k in @('Reports', 'DataSets')) {
    $set = @($all | Where-Object { $_.Kind -eq $k })
    if ($set.Count -eq 0) { continue }
    Write-Host ("{0,-11} : {1} saved, {2} unchanged, {3} failed (of {4})" -f $k,
        @($set | Where-Object { $_.Status -eq 'saved' }).Count,
        @($set | Where-Object { $_.Status -eq 'unchanged' }).Count,
        @($set | Where-Object { $_.Status -eq 'failed' }).Count, $set.Count)
}
$withShared = @($reports | Where-Object { $_.SharedDataSets -and [int]$_.SharedDataSets -gt 0 }).Count
if ($withShared -gt 0 -and -not $IncludeSharedDataSets) {
    Write-Host ("Note        : {0} report(s) take their SQL from a shared dataset; add -IncludeSharedDataSets to pull those too." -f $withShared)
}
Write-Host ("Folder      : {0}" -f $OutDir)
Write-Host ("Manifest    : {0}" -f $manifestPath)
if ($datasetsError) { Write-Host ("DataSets    : NOT pulled -- {0}" -f $datasetsError) -ForegroundColor Red }
if ($failed.Count -gt 0) {
    Write-Host ''
    Write-Host 'Failed:' -ForegroundColor Red
    foreach ($f in $failed) { Write-Host ("  {0} -- {1}" -f $f.Path, $f.Error) -ForegroundColor Red }
}
if ($failed.Count -gt 0 -or $datasetsError) { exit 1 }
exit 0
