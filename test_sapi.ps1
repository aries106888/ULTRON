Add-Type -AssemblyName System.Speech
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
$voices = $synth.GetInstalledVoices()
foreach ($voice in $voices) {
    Write-Host $voice.VoiceInfo.Name
}
Write-Host "SAPI test complete"

