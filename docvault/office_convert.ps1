# Save one Office file in a different format with the installed Microsoft Office.
# Keep this file ASCII only. Windows PowerShell 5.1 reads it with the system code page.
param(
    [Parameter(Mandatory = $true)][ValidateSet('word', 'excel', 'ppt')][string]$Kind,
    [Parameter(Mandatory = $true)][string]$Src,
    [Parameter(Mandatory = $true)][string]$Dst,
    [Parameter(Mandatory = $true)][int]$Format,
    [string]$PidFile
)
$ErrorActionPreference = 'Stop'
$procName = @{ word = 'WINWORD'; excel = 'EXCEL'; ppt = 'POWERPNT' }[$Kind]
$progId = @{ word = 'Word.Application'; excel = 'Excel.Application'; ppt = 'PowerPoint.Application' }[$Kind]

$before = @(Get-Process -Name $procName -ErrorAction SilentlyContinue | ForEach-Object { $_.Id })
$app = New-Object -ComObject $progId
# The process that this script started. It is empty when the script attached to a
# program that was open already (PowerPoint has one instance only).
$started = @(Get-Process -Name $procName -ErrorAction SilentlyContinue |
        Where-Object { $before -notcontains $_.Id } | ForEach-Object { $_.Id })
if ($PidFile) { [IO.File]::WriteAllText($PidFile, ($started -join ',')) }

$code = 0
try {
    try { $app.AutomationSecurity = 3 } catch { }  # 3 = macros disabled.
    # The password 'x' makes a protected file fail. Without it, Office shows a prompt and stops.
    if ($Kind -eq 'word') {
        $app.Visible = $false
        $app.DisplayAlerts = 0
        # FileName, ConfirmConversions, ReadOnly, AddToRecentFiles, PasswordDocument
        $doc = $app.Documents.Open($Src, $false, $true, $false, 'x')
        try { $doc.SaveAs2($Dst, $Format) } finally { $doc.Close(0) }
    }
    elseif ($Kind -eq 'excel') {
        $app.Visible = $false
        $app.DisplayAlerts = $false
        $app.EnableEvents = $false
        $app.AskToUpdateLinks = $false
        # Filename, UpdateLinks, ReadOnly, Format, Password
        $wb = $app.Workbooks.Open($Src, 0, $true, [Type]::Missing, 'x')
        try { $wb.SaveAs($Dst, $Format) } finally { $wb.Close($false) }
    }
    else {
        # FileName, ReadOnly (-1 = true), Untitled, WithWindow
        $pres = $app.Presentations.Open($Src, -1, 0, 0)
        try { $pres.SaveAs($Dst, $Format) } finally { $pres.Close() }
    }
}
catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    $code = 1
}
finally {
    # Do not close a program that the user had open before this script.
    if ($started.Count -gt 0) { try { $app.Quit() } catch { } }
    [void][Runtime.InteropServices.Marshal]::ReleaseComObject($app)
}
exit $code
