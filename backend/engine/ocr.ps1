param([Parameter(Mandatory=$true)][string]$ImagePath, [string]$Language = 'zh-Hans-CN')
$ErrorActionPreference = 'Stop'
[void][System.Reflection.Assembly]::LoadWithPartialName('System.Runtime.WindowsRuntime')
$extension = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Length -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
} | Select-Object -First 1
function Await-Result($operation, [type]$resultType) {
    $task = $extension.MakeGenericMethod($resultType).Invoke($null, @($operation))
    $task.GetAwaiter().GetResult()
}
$storageType = [Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime]
$streamType = [Windows.Storage.Streams.IRandomAccessStream,Windows.Storage.Streams,ContentType=WindowsRuntime]
$decoderType = [Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
$bitmapType = [Windows.Graphics.Imaging.SoftwareBitmap,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
$engineType = [Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]
$resultType = [Windows.Media.Ocr.OcrResult,Windows.Foundation,ContentType=WindowsRuntime]
$accessType = [Windows.Storage.FileAccessMode,Windows.Storage,ContentType=WindowsRuntime]
$languageType = [Windows.Globalization.Language,Windows.Globalization,ContentType=WindowsRuntime]
$item = Await-Result ($storageType::GetFileFromPathAsync($ImagePath)) $storageType
$stream = Await-Result ($item.OpenAsync($accessType::Read)) $streamType
try {
    $decoder = Await-Result ($decoderType::CreateAsync($stream)) $decoderType
    $bitmap = Await-Result ($decoder.GetSoftwareBitmapAsync()) $bitmapType
    try {
        $engine = $engineType::TryCreateFromLanguage($languageType::new($Language))
        if (!$engine) { throw "Recognizer language unavailable: $Language" }
        $result = Await-Result ($engine.RecognizeAsync($bitmap)) $resultType
        $lines = @(
            foreach ($line in $result.Lines) {
                $words = @($line.Words)
                if (!$words.Count) { continue }
                $left = ($words | ForEach-Object { $_.BoundingRect.X } | Measure-Object -Minimum).Minimum
                $top = ($words | ForEach-Object { $_.BoundingRect.Y } | Measure-Object -Minimum).Minimum
                $right = ($words | ForEach-Object { $_.BoundingRect.X + $_.BoundingRect.Width } | Measure-Object -Maximum).Maximum
                $bottom = ($words | ForEach-Object { $_.BoundingRect.Y + $_.BoundingRect.Height } | Measure-Object -Maximum).Maximum
                @{text=$line.Text; x=$left; y=$top; width=($right-$left); height=($bottom-$top)}
            }
        )
        [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
        ConvertTo-Json -InputObject @{ lines=$lines; width=$bitmap.PixelWidth; height=$bitmap.PixelHeight } -Depth 4 -Compress
    } finally { $bitmap.Dispose() }
} finally { $stream.Dispose() }
