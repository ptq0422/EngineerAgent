param([string]$DocumentPath, [string]$Pages)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$methods = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 }
$resultMethod = $methods | Where-Object { $_.IsGenericMethod -and $_.GetGenericArguments().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' } | Select-Object -First 1
$actionMethod = $methods | Where-Object { $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncAction' } | Select-Object -First 1
function Wait-PageResult($op, [type]$type) {
    $task = $resultMethod.MakeGenericMethod($type).Invoke($null, @($op))
    $task.GetAwaiter().GetResult()
}
$fileType = [Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime]
$pdfType = [Windows.Data.Pdf.PdfDocument,Windows.Data.Pdf,ContentType=WindowsRuntime]
$decoderType = [Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
$bitmapType = [Windows.Graphics.Imaging.SoftwareBitmap,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
$resultType = [Windows.Media.Ocr.OcrResult,Windows.Media.Ocr,ContentType=WindowsRuntime]
$lang = [Windows.Globalization.Language,Windows.Globalization,ContentType=WindowsRuntime]::new('zh-CN')
$engine = [Windows.Media.Ocr.OcrEngine,Windows.Media.Ocr,ContentType=WindowsRuntime]::TryCreateFromLanguage($lang)
if (!$engine) { throw 'Missing Chinese OCR' }
$file = Wait-PageResult ($fileType::GetFileFromPathAsync($DocumentPath)) $fileType
$pdf = Wait-PageResult ($pdfType::LoadFromFileAsync($file)) $pdfType
foreach ($number in $Pages.Split(',')) {
    $page = $pdf.GetPage([int]$number - 1)
    $stream = [Windows.Storage.Streams.InMemoryRandomAccessStream,Windows.Storage.Streams,ContentType=WindowsRuntime]::new()
    $bitmap = $null
    try {
        $options = [Windows.Data.Pdf.PdfPageRenderOptions,Windows.Data.Pdf,ContentType=WindowsRuntime]::new()
        $options.DestinationWidth = [uint32][Math]::Min(1640.0, 3000.0 * $page.Size.Width / $page.Size.Height)
        $actionMethod.Invoke($null, @($page.RenderToStreamAsync($stream,$options))).GetAwaiter().GetResult() | Out-Null
        $stream.Seek(0)
        $decoder = Wait-PageResult ($decoderType::CreateAsync($stream)) $decoderType
        $bitmap = Wait-PageResult ($decoder.GetSoftwareBitmapAsync()) $bitmapType
        $result = Wait-PageResult ($engine.RecognizeAsync($bitmap)) $resultType
        @{page=[int]$number; lines=@($result.Lines | ForEach-Object { $_.Text })} | ConvertTo-Json -Compress
    } finally {
        if ($bitmap) { $bitmap.Dispose() }
        $stream.Dispose()
        $page.Dispose()
    }
}
