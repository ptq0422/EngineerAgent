$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$dialog = [System.Windows.Forms.FolderBrowserDialog]::new()
$owner = [System.Windows.Forms.Form]::new()
try {
    $dialog.Description = '选择 EngineerAgent 工作区文件夹'
    $dialog.RootFolder = [Environment+SpecialFolder]::Desktop
    $dialog.ShowNewFolderButton = $true
    $initial = $env:ENGINEER_PICKER_INITIAL
    if (-not $initial -or -not [System.IO.Directory]::Exists($initial)) {
        $initial = [Environment]::GetFolderPath([Environment+SpecialFolder]::MyDocuments)
    }
    if ($initial -and [System.IO.Directory]::Exists($initial)) {
        $dialog.SelectedPath = $initial
    }
    $owner.Text = 'EngineerAgent 成果目录'
    $owner.StartPosition = [System.Windows.Forms.FormStartPosition]::CenterScreen
    $owner.ShowInTaskbar = $true
    $owner.TopMost = $true
    $owner.Size = [System.Drawing.Size]::new(360, 100)
    $owner.Show()
    [void]$owner.Activate()
    if ($dialog.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) {
        [Console]::WriteLine($dialog.SelectedPath)
    }
} finally {
    $dialog.Dispose()
    $owner.Dispose()
}
