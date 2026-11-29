# 인사이트 스크립트 추출기 — Windows 실행 파일(.exe) 만들기
# 사용: 이 폴더에서  powershell -ExecutionPolicy Bypass -File build.ps1
# 결과: dist\인사이트_스크립트_추출기.exe  (설치 없이 더블클릭 실행)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Test-Path .venv)) { py -3.12 -m venv .venv }
.\.venv\Scripts\python -m pip install -q --upgrade pyinstaller pytest
.\.venv\Scripts\python -m pytest -q
if ($LASTEXITCODE -ne 0) { throw "테스트 실패 — 빌드를 멈춥니다." }

.\.venv\Scripts\pyinstaller --noconfirm --clean --onefile --windowed `
    --name "인사이트_스크립트_추출기" `
    --distpath dist --workpath build --specpath build `
    app.py
if ($LASTEXITCODE -ne 0) { throw "빌드 실패" }
Write-Host "완료: dist\인사이트_스크립트_추출기.exe"
