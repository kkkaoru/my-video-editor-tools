# Prepares a Windows host for replay.face_columns_clip's remote parts (REPLAY_REMOTE_SSH):
# everything under %USERPROFILE%\replay-offload, user scope only, no admin.
#   scp scripts/remote-sr-setup.ps1 HOST:replay-offload-setup.ps1
#   ssh HOST powershell -NoProfile -ExecutionPolicy Bypass -File replay-offload-setup.ps1
$ErrorActionPreference = "Stop"
$root = Join-Path $env:USERPROFILE "replay-offload"
foreach ($name in "bin", "media", "jobs", "parts", "src\replay", "tmp") {
    New-Item -ItemType Directory -Force (Join-Path $root $name) | Out-Null
}
$env:TEMP = $env:TMP = Join-Path $root "tmp"
$build = "ffmpeg-n9.0-latest-win64-gpl-9.0"
if (-not (Test-Path (Join-Path $root "bin\ffmpeg.exe"))) {
    $zip = Join-Path $root "tmp\ffmpeg.zip"
    curl.exe -sSfL -o $zip "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/$build.zip"
    tar.exe -xf $zip -C (Join-Path $root "tmp")
    foreach ($tool in "ffmpeg.exe", "ffprobe.exe") {
        Copy-Item (Join-Path $root "tmp\$build\bin\$tool") (Join-Path $root "bin")
    }
    Remove-Item -Recurse -Force $zip, (Join-Path $root "tmp\$build")
}
# PyTorch on ROCm (DirectML is never used, user 2026-11-14): AMD TheRock's multi-arch nightly for
# gfx1030 (RX 6900 XT), all of one build date. The wheels bundle their own HIP runtime, MIOpen and
# rocBLAS; only the Adrenalin kernel driver comes from the system. MIOpen caches go to rocm\cache.
$venv = Join-Path $root "backends\rocm\venv"
New-Item -ItemType Directory -Force (Join-Path $root "backends\rocm\cache\miopen") | Out-Null
if (-not (Test-Path (Join-Path $venv "Scripts\python.exe"))) {
    uv venv --python 3.12 $venv -q
}
$py = Join-Path $venv "Scripts\python.exe"
$build = "2.13.0+rocm10.1.0a20260822"
uv pip install -q --python $py --index-url https://rocm.nightlies.amd.com/whl-multi-arch/ `
    "torch==$build" "amd-torch-device-gfx1030==$build" "rocm-sdk-device-gfx1030==10.1.0a20260822"
uv pip install -q --python $py numpy
& (Join-Path $root "bin\ffmpeg.exe") -hide_banner -version | Select-Object -First 1
& $py -c "import torch; print(torch.__version__, torch.cuda.is_available(), torch.cuda.get_device_properties(0).gcnArchName)"
