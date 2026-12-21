# WM AI Core Windows 운영 점검과 복구

2026년 12월 18일 KST 기준입니다. Windows는 Core 포트 `8100`, Ollama 포트 `11434`, SearXNG 포트 `8888`을 기준으로 점검합니다. `wmenc-ai-web`의 개발 서버는 Mac에서 실행하며 운영 프론트엔드는 별도로 호스팅합니다. Market 전환 및 기존 워커 복구에는 [A/S 전환 절차](windows-as-cutover.md)를 사용합니다.

## 현재 확인 결과와 적용 순서

| 항목 | 확인 결과 | 운영 작업 |
| --- | --- | --- |
| Windows Ollama와 SearXNG | Mac에서 Ollama `0.40.22` 응답 및 SearXNG `/healthz`, 일반 검색 요청의 HTTP 200 확인 | Windows에서 실제 프로세스 소유 계정, Docker 엔진의 시작 조건 및 재부팅 후 상태 확인 |
| Windows Core | LAN의 `192.168.0.198:8100/health` 연결 시도는 4초 후 시간 초과. 공개 API는 응답함 | Windows에서 Core가 `127.0.0.1:8100`만 듣고 있는지 확인하고 작업 스케줄러의 시작 및 재시작 검증 |
| 공개 Windows API | `ai-web-api.wmenc.co.kr`에서 미인증 컨텍스트·채팅과 잘못된 토큰은 JSON 401 및 `no-store`, 개발 경로·Market 접수 경로는 404 | 별도 네트워크와 실제 승인 세션으로 재검증 |
| 웹 개발과 공개 호스트 | Mac Vite의 `/`는 200, Vite를 통한 컨텍스트 호출은 Core의 `401 auth_required`. `ai.wmenc.co.kr`의 `/`와 컨텍스트 경로는 Cloudflare `502 origin_bad_gateway` | `ai`에 지정된 실제 DNS 대상, 라우팅 규칙 및 호스팅 서비스 상태를 확인 |
| Supabase | Core 코드는 프로젝트 발급자·역할·만료 확인 후 프로젝트 Auth의 `/auth/v1/user`에서 세션을 확인함. Data API 및 기존 Edge 조회에는 요청 사용자 토큰을 전달 | 정상 실계정 A/B와 운영 RLS의 행 격리 확인. 공개 401만으로 로그인 성공이나 RLS는 판정할 수 없음 |
| 사용량 및 장애 | 단일 Core 프로세스의 모델 슬롯, 사용자별 동시 요청·시간 창당 요청 수 제한, Market 대기열, 서비스별 타임아웃이 구현돼 있음 | 부하가 집중될 때 429, 스트림 취소, GPU 메모리, 콜백 상태 측정. Windows의 재시작 설정과 장애 알림 설치 여부 확인 |
| 로그 및 배포 | CLI 기본 설정은 원문 URL이 들어가는 Uvicorn 액세스 로그를 끔. A/S 단계 및 콜백 로그와 실행 확인 도구가 있음 | 순환 운영 로그를 켜고, 비밀 설정을 분리해 새 릴리스 폴더와 직전 릴리스로 복구 연습 |

1. Windows에서 현재 리스너, 서비스 및 작업 스케줄러를 확인합니다. 실행 계정과 배포본 식별값을 기록하고 비밀 설정의 접근 권한과 백업을 확인합니다.
2. 승인된 점검 시간에 Core와 Ollama의 시작·재시작을 검증하고, Docker 엔진과 SearXNG의 시작 조건을 확인합니다. 콘솔에 로그인하기 전까지 포함하는 재부팅 검사를 수행합니다.
3. 공개 Core API에서 경로 격리, 실제 로그인과 RLS, NDJSON 및 동시 요청을 검증합니다. 웹 호스트의 502는 해당 호스팅 원본에서 조사합니다.
4. 검증용 호스트에서 `wmenc-ai-web` 운영 빌드와 동일 출처 API를 확인한 뒤, 승인된 `ai.wmenc.co.kr` 경로로 공개합니다.

## 1. Windows에서 현재 상태 확인

관리 PowerShell에서 현재 경로를 입력합니다. 새 릴리스 명령에는 테스트를 통과한 절대 경로를 사용합니다.

```powershell
$coreDir = (Resolve-Path -LiteralPath (Read-Host '실행 중인 Core 배포 폴더')).Path
$corePort = 8100
$coreTask = 'WM AI Core'
$corePy = Join-Path $coreDir '.venv\Scripts\python.exe'
Set-Location -LiteralPath $coreDir
Get-NetTCPConnection -State Listen -LocalPort 8000,8100,11434,8888 -ErrorAction SilentlyContinue |
    Select-Object LocalAddress, LocalPort, OwningProcess
Get-Process -Name '*ollama*','*docker*','cloudflared' -ErrorAction SilentlyContinue |
    Select-Object ProcessName,Id,StartTime
Get-Service -Name 'cloudflared','com.docker.service' -ErrorAction SilentlyContinue |
    Select-Object Name,Status,StartType
Get-ScheduledTask | Where-Object { $_.TaskName -match 'WM AI|Ollama|SearXNG|cloudflared|Docker' } |
    Select-Object TaskName,TaskPath,State
Get-Command ffmpeg,ffprobe -ErrorAction Stop | Select-Object Name,Source
& $corePy -m scripts.check_deployment --port $corePort --running
```

`check_deployment`는 모델 설치, SearXNG, 로컬 Core 및 Market 접수 인증을 점검합니다. 비밀값이 설정된 경우 Core 로컬에서 빈 접수 요청의 HTTP 422까지 확인합니다. `--verify-callback`은 승인된 콜백 계약 점검이 필요할 때만 [A/S 전환 절차](windows-as-cutover.md)에 따라 별도로 실행합니다. 환경 전체, 서비스 명령줄, Docker 환경 및 터널 토큰은 점검 결과에 담지 않습니다.

Windows 방화벽에서 포트가 지정된 인바운드 허용 규칙과 원격 주소 범위를 확인합니다. 프로그램별 규칙, 포트 범위와 공유기 포트 포워딩도 관리 화면에서 확인합니다. 공개 접속은 승인된 터널 경로를 사용하고, LAN에서 사용하는 Ollama·SearXNG는 허용한 원격 주소로 범위를 제한합니다. [Microsoft 방화벽 포트 검사](https://learn.microsoft.com/en-us/powershell/module/netsecurity/get-netfirewallportfilter)

```powershell
$portsToCheck = '8100','8888','11434'
$inbound = Get-NetFirewallPortFilter -PolicyStore ActiveStore |
    Where-Object { @($_.LocalPort | Where-Object { $_ -in $portsToCheck }).Count -gt 0 } |
    Get-NetFirewallRule | Where-Object { $_.Enabled -eq 'True' -and $_.Direction -eq 'Inbound' }
$inbound | Select-Object DisplayName,Action,Profile
$inbound | Get-NetFirewallAddressFilter | Select-Object InstanceID,RemoteAddress
```

## 2. 비밀 설정과 실행 계정

| 설정 위치 | 필요한 값 |
| --- | --- |
| Core 릴리스의 `.env` | `OLLAMA_BASE_URL`, `OLLAMA_MODEL`, `SEARXNG_BASE_URL`, Supabase HTTPS 주소와 publishable 키 또는 기존 anon 키, `WM_AI_WEB_*` |
| Core의 서버 전용 설정 | `AI_BACKEND_SECRET`, `AS_AI_CALLBACK_SECRET`, `AS_AI_CALLBACK_URL`, 필요한 `KMA_SERVICE_KEY`, `KAKAO_REST_API_KEY` |
| Ollama 실행 계정 또는 서비스 | 설치된 모델의 저장 경로와 현재 바인딩. 같은 호스트의 Core만 연결하면 루프백을 우선 검토하고, 승인된 LAN 개발 연결이 필요하면 Windows 방화벽에서 해당 네트워크로 범위를 제한 |
| Cloudflare 및 Supabase 관리 | 터널 자격 증명과 Edge Secrets는 각각 승인된 실행 계정 및 비밀 저장소에서 관리 |
| Web 빌드 공개 설정 | 같은 프로젝트의 `VITE_SUPABASE_URL`, `VITE_SUPABASE_PUBLISHABLE_KEY` 및 필요한 경우 카카오 지도 JavaScript 공개 키 |

Core는 `app/config.py`가 있는 배포본의 `.env`를 읽고 프로세스 환경값으로 덮어씁니다. 배포 셸과 작업 스케줄러 계정의 환경이 다를 수 있으니 두 곳에서 설정 여부를 확인합니다. Supabase 서버 비밀 키와 `service_role`은 인증 검증과 브라우저 빌드에 사용하지 않습니다. 로컬 운영 설정은 소스 및 로그와 분리하고 승인된 비밀 저장소에 백업합니다. [Supabase API 키](https://supabase.com/docs/guides/api/api-keys)

신규 릴리스의 `.env`를 보호하는 예시입니다. 기존 파일의 ACL을 먼저 확인하고 운영 계정과 관리 계정을 확인한 뒤 실행합니다. 기존 명시적 권한은 적용 후에도 남을 수 있으므로, 아래 출력에서 다른 계정의 권한을 확인합니다. [Microsoft icacls](https://learn.microsoft.com/en-us/windows-server/administration/windows-commands/icacls)

```powershell
$runUser = Read-Host 'Core 전용 Windows 계정 (컴퓨터 또는 도메인\계정)'
$runSid = ([System.Security.Principal.NTAccount]::new($runUser)).Translate([System.Security.Principal.SecurityIdentifier]).Value
$coreEnvFile = Join-Path $coreDir '.env'
icacls.exe $coreEnvFile
icacls.exe $coreEnvFile /grant:r "*${runSid}:(R)" '*S-1-5-18:(F)' '*S-1-5-32-544:(F)'
if ($LASTEXITCODE -ne 0) { throw '환경 파일 권한 부여 실패' }
icacls.exe $coreEnvFile /inheritance:r
if ($LASTEXITCODE -ne 0) { throw '환경 파일 권한 상속 해제 실패' }
icacls.exe $coreEnvFile
```

운영 계정에 릴리스 및 Python·FFmpeg 실행 권한, `.env` 읽기 권한, 승인된 NTFS 로그 폴더의 쓰기 권한을 부여합니다. Core `.env`에 쓸 수 있는 권한은 배포 관리자에게만 둡니다. 터널 토큰·서버 간 키·KMA/Kakao 키를 교체할 때는 기존 수신처와 함께 검증한 후 폐기합니다. 토큰, API 키, 고객 질의·주소·좌표, 서명 URL은 CLI 인수·PowerShell transcript·이슈·Git에 넣지 않습니다.

## 3. 자동 실행과 재시작

### Core 및 Ollama

동일한 포트를 쓰는 기존 실행 방식이 있으면 먼저 작업 이름, 실행 계정, 포트와 배포본을 기록합니다. 설정을 새로 등록하는 경우 아래 블록을 관리자 PowerShell에서 실행합니다. `Get-Credential`에는 Windows 작업 계정 자격을 입력합니다. 기존 작업이 등록돼 있으면 등록 내용을 검토한 뒤 기존 작업을 관리합니다. [Microsoft 시작 트리거](https://learn.microsoft.com/en-us/powershell/module/scheduledtasks/new-scheduledtasktrigger) · [재시작과 실행 한도](https://learn.microsoft.com/en-us/powershell/module/scheduledtasks/new-scheduledtasksettingsset) · [작업 등록](https://learn.microsoft.com/en-us/powershell/module/scheduledtasks/register-scheduledtask)

```powershell
$logDir = (Resolve-Path -LiteralPath (Read-Host '운영 계정만 쓸 수 있는 Core 로그 폴더')).Path
$taskCredential = Get-Credential -UserName $runUser -Message 'Core 작업 실행 계정'
if ($null -eq $taskCredential) { throw '작업 계정 확인이 필요합니다.' }
$coreArgs = '-m app --port {0} --log-dir "{1}"' -f $corePort, $logDir
$coreAction = New-ScheduledTaskAction -Execute $corePy -Argument $coreArgs -WorkingDirectory $coreDir
$startup = New-ScheduledTaskTrigger -AtStartup
$taskSettings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
if (Get-ScheduledTask -TaskName $coreTask -ErrorAction SilentlyContinue) { throw '기존 Core 작업을 먼저 확인하세요.' }
Register-ScheduledTask -TaskName $coreTask -Action $coreAction -Trigger $startup -Settings $taskSettings `
    -User $taskCredential.UserName -Password ($taskCredential.GetNetworkCredential().Password) -RunLevel Limited -ErrorAction Stop | Out-Null
Remove-Variable taskCredential
```

Core의 수동 실행 또는 기존 작업을 유지보수 시간에 정리하고 8100이 비어 있을 때 아래를 실행합니다. 처리 중인 A/S는 접수와 콜백 로그를 대조해 완료된 뒤 작업을 전환합니다. 앱이 초기화 중이면 수 초 후 두 번째 명령으로 상태를 다시 확인합니다.

```powershell
Start-ScheduledTask -TaskName $coreTask
Get-ScheduledTask -TaskName $coreTask | Select-Object TaskName,State
Get-ScheduledTaskInfo -TaskName $coreTask | Select-Object LastRunTime,LastTaskResult
& $corePy -m scripts.check_deployment --port $corePort --running
```

Ollama가 이미 Windows 서비스로 관리되면 기존 서비스를 유지하고 서비스 시작 및 복구 상태를 확인합니다. 트레이 앱으로만 실행 중이면 현재 모델 폴더에 접근할 수 있는 계정에서 포트를 쓰는 트레이 앱을 종료하고 해당 계정의 로그인 자동 실행을 해제한 뒤 다음 작업을 등록합니다. 운영용 standalone CLI를 준비할 때도 기존 모델 파일 위치와 서비스 버전을 기록하고 같은 모델을 사용하는지 확인합니다. [Ollama Windows 설치 및 standalone CLI](https://docs.ollama.com/windows)

```powershell
$ollamaExe = (Resolve-Path -LiteralPath (Read-Host '운영 계정이 실행 가능한 ollama.exe 경로')).Path
$ollamaUser = Read-Host 'Ollama 모델 경로를 사용할 Windows 계정'
$ollamaCredential = Get-Credential -UserName $ollamaUser -Message 'Ollama 작업 실행 계정'
if ($null -eq $ollamaCredential) { throw '작업 계정 확인이 필요합니다.' }
$ollamaTask = 'WM AI Ollama'
if (Get-ScheduledTask -TaskName $ollamaTask -ErrorAction SilentlyContinue) { throw '기존 Ollama 작업을 확인하세요.' }
if (Get-NetTCPConnection -State Listen -LocalPort 11434 -ErrorAction SilentlyContinue) { throw '기존 Ollama 리스너를 확인하세요.' }
$ollamaAction = New-ScheduledTaskAction -Execute $ollamaExe -Argument 'serve' -WorkingDirectory (Split-Path $ollamaExe)
Register-ScheduledTask -TaskName $ollamaTask -Action $ollamaAction -Trigger $startup -Settings $taskSettings `
    -User $ollamaCredential.UserName -Password ($ollamaCredential.GetNetworkCredential().Password) -RunLevel Limited -ErrorAction Stop | Out-Null
Remove-Variable ollamaCredential
Start-ScheduledTask -TaskName $ollamaTask
```

실제 작업 계정의 `OLLAMA_MODELS`, `OLLAMA_HOST`, `PATH`와 NVIDIA 드라이버 접근을 확인합니다. 첫 실행에서 기존 모델이 검색되지 않으면 경로와 권한을 먼저 확인합니다. 트레이 앱과 `ollama serve`가 같은 포트에서 중복 실행되는지 리스너와 PID로 확인합니다.

### Docker와 SearXNG

Docker를 운영하는 Windows 계정에서 아래를 실행합니다. 컨테이너 이름은 `docker ps`의 결과를 사용합니다. 예시 정책은 명시적으로 중지한 컨테이너는 그대로 두고 실행 중 장애와 Docker 재시작 후의 복구를 지원합니다. Compose 파일을 사용하는 경우 해당 서비스의 `restart: unless-stopped`도 배포본에 반영합니다. [Docker 컨테이너 재시작 정책](https://docs.docker.com/engine/containers/start-containers-automatically/)

```powershell
docker info --format 'Engine={{.ServerVersion}} OSType={{.OSType}}'
docker ps -a --format 'table {{.Names}}\t{{.Image}}\t{{.Status}}\t{{.Ports}}'
$searxContainer = Read-Host '현재 SearXNG 컨테이너 이름'
docker inspect --format 'restart={{.HostConfig.RestartPolicy.Name}} retries={{.HostConfig.RestartPolicy.MaximumRetryCount}}' $searxContainer
# 기존 정책을 기록한 뒤 유지보수 시간에 적용
docker update --restart unless-stopped $searxContainer
docker inspect --format 'state={{.State.Status}} restart={{.HostConfig.RestartPolicy.Name}} count={{.RestartCount}}' $searxContainer
```

Docker Desktop의 로그인 자동 시작은 **Settings → General → Start Docker Desktop when you sign in**에서 관리합니다. 이 설정과 컨테이너 정책은 사용자 로그인 뒤 복구를 지원합니다. Windows 콘솔 로그인 없이 검색까지 복구해야 한다면 재부팅 뒤 로그인 전에 SearXNG에 직접 접근하는 시험이 필요합니다. 현재 Docker 엔진이 그때 올라오지 않는 경우에는 자동 부팅이 확인된 Linux Docker 호스트 또는 Linux VM에서 SearXNG를 운영하는 방안을 승인 후 적용합니다. `com.docker.service`의 시작 유형만으로 Linux 컨테이너 실행을 판정할 수 없습니다. [Docker Desktop 시작 설정](https://docs.docker.com/desktop/settings-and-maintenance/settings/) · [Windows Docker 서비스 역할](https://docs.docker.com/desktop/setup/install/windows-permission-requirements)

이미 승인된 Hyper-V Linux VM으로 이전하는 경우 Windows에서 `Set-VM -Name $searchVm -AutomaticStartAction Start -AutomaticStopAction ShutDown`으로 해당 VM의 부팅 정책을 설정합니다. Linux 게스트에서 `sudo systemctl enable --now docker`를 실행하고 이전한 Compose 폴더에서 `docker compose up -d`로 확인합니다. `$searchVm`에는 SearXNG를 운영하도록 승인된 VM 이름을 사용합니다. 기존 데이터와 검색 설정을 옮기고 새 엔드포인트 건강 상태를 확인한 뒤에만 Core의 `SEARXNG_BASE_URL` 전환을 검토합니다. [Microsoft Hyper-V Set-VM](https://learn.microsoft.com/en-us/powershell/module/hyper-v/set-vm) · [Docker Engine 부팅 자동 시작](https://docs.docker.com/engine/install/linux-postinstall/#configure-docker-to-start-on-boot-with-systemd)

### Cloudflare 커넥터

`cloudflared`가 이미 Windows 서비스라면 현재 시작 및 복구 정책을 확인합니다. 기존 서비스 이름과 터널 연결을 확인하고 변경 승인 후 필요한 경우 두 번째 블록을 실행합니다. 수동 실행 중이라면 현재 터널의 관리 방식에 맞춘 설치를 먼저 계획합니다. [Cloudflare Windows 서비스](https://developers.cloudflare.com/tunnel/features/locally-managed-tunnels/as-a-service/windows/) · [Microsoft 서비스 실패 처리](https://learn.microsoft.com/en-us/previous-versions/windows/it-pro/windows-server-2012-r2-and-2012/cc742019(v=ws.11))

```powershell
Get-Service -Name cloudflared | Select-Object Name,Status,StartType
sc.exe qfailure cloudflared
```

```powershell
Set-Service -Name cloudflared -StartupType Automatic
sc.exe failure cloudflared reset= 86400 actions= restart/5000/restart/15000/restart/60000
sc.exe qfailure cloudflared
```

### 복구 시험

먼저 로그인 상태에서 각 리스너와 응답을 확인합니다. 승인된 유지보수 시간에 Windows 재부팅 뒤 콘솔에 로그인하기 전에 다른 기기에서 공개 API를 확인합니다. LAN 접근이 승인된 경우 Ollama와 SearXNG도 확인합니다. 로그인 후 Windows 작업 결과, 컨테이너 재시작 횟수, Core 로그와 시각을 대조합니다. Core 작업 강제 종료와 SearXNG 프로세스 비정상 종료의 자동 복구를 검증할 때는 승인된 테스트 환경을 사용합니다. 운영 중 `Stop-ScheduledTask`와 `docker stop`은 계획 정지를 수행하므로 실패 복구 검증 근거로 기록하지 않습니다.

## 4. HTTPS와 Web 배포 점검

`wmenc-ai-web`은 Mac에서 `npm run dev`로 실행할 때 `/api/v1/web/*`를 `WM_AI_CORE_DEV_TARGET`으로 프록시합니다. 확인한 Mac 설정은 `https://ai-web-api.wmenc.co.kr`입니다. 임시 복사본에서 Vite를 실행해 화면 HTTP 200과 실제 공개 Core의 `401 auth_required`, `Cache-Control: no-store`를 확인했습니다. `npm run build`는 `dist/`를 만들며, 동일 출처의 API 프록시는 운영 호스팅에 설정합니다. GitHub 기본 브랜치에서 GitHub Pages와 Actions 배포 워크플로가 확인되지 않았습니다. [Web 개발 프록시 설정](https://github.com/wmencjaewoon-cell/wmenc-ai-web/blob/main/vite.config.ts)

| 공개 호스트 | 실제 검증 결과 |
| --- | --- |
| `wmenc.co.kr` / `www.wmenc.co.kr` | 루트 도메인은 `www`로 301 이동합니다. `www`의 공개 CNAME은 `wmencwebopen.onrender.com`이며 HTTP 200과 Express 응답을 확인했습니다. [홈페이지 실행 코드](https://github.com/wmencjaewoon-cell/wmencwebopen/blob/main/server/index.ts) |
| `interior-market.wmenc.co.kr` | HTTP 200의 Expo 웹 빌드와 Render `Rndr-Id` 헤더를 확인했습니다. 앱은 `web.output=static`이며 해당 Expo 프로젝트의 Hosting 배포와 별칭 조회는 각각 0건입니다. Render의 정확한 서비스명·유형은 관리자 화면에서 확인합니다. [Render 요청 헤더](https://render.com/docs/logging#tracing-with-requestid-and-rndr-id) |
| `ai-web-api.wmenc.co.kr` | 루트 HTTP 404, 웹 컨텍스트 HTTP 401과 Core의 `auth_required`를 확인했습니다. Cloudflare가 전달하는 Windows API 경로입니다. 실제 터널의 원본 주소와 경로는 관리자 설정에서 확인합니다. |
| `ai.wmenc.co.kr` | `/`와 `/api/v1/web/user/context`가 모두 `502 origin_bad_gateway`입니다. Cloudflare 응답에서 원본 응답 오류를 확인했습니다. 실제 웹 호스팅 서비스와 그 서비스의 장애 원인은 공개 응답으로 확정할 수 없습니다. [Cloudflare 502 안내](https://developers.cloudflare.com/support/troubleshooting/http-status-codes/cloudflare-5xx-errors/error-502-504/) |

```powershell
Resolve-DnsName ai-web-api.wmenc.co.kr
Resolve-DnsName ai.wmenc.co.kr
& $corePy -m scripts.check_web_operations --https-url https://ai-web-api.wmenc.co.kr
& $corePy -m scripts.check_web_operations --https-url https://ai.wmenc.co.kr --site
```

1. Cloudflare의 `wmenc.co.kr` DNS 화면에서 `ai`와 `ai-web-api`의 레코드 유형과 대상 값을 확인합니다. 프록시된 DNS는 공개 조회에 Cloudflare 주소를 반환하므로 같은 IP로 보이는 호스트도 각각 확인합니다. `ai`에 Origin Rule이나 Worker 경로가 연결돼 있으면 실제 요청에 적용되는 대상도 확인합니다. [Cloudflare DNS 프록시](https://developers.cloudflare.com/fundamentals/concepts/how-cloudflare-works/)
2. `ai`의 확인된 대상이 Render 또는 다른 웹 호스팅이면 해당 프로젝트의 Custom Domains, 최근 배포, 호스팅 기본 URL, 로그를 확인합니다. 확인된 대상이 Cloudflare Tunnel이면 해당 터널의 Published application에서 호스트, 경로와 원본 `Service`를 확인합니다. 로컬 관리형 터널이라면 실제 설정 파일로 `cloudflared tunnel ingress rule https://ai.wmenc.co.kr/`를 실행해 적용 규칙을 확인합니다. 점검 때 재현한 `/`의 Ray ID는 `a6bc4efa0a321e11-LAX`입니다. [Cloudflare Tunnel 오류](https://developers.cloudflare.com/cloudflare-one/troubleshooting/tunnel/)
3. Windows에서는 확인된 `ai-web-api` 원본의 Core 리스너와 `/health`를 점검합니다. Core와 터널 커넥터가 같은 호스트의 루프백을 사용하도록 실제로 설정돼 있으면 해당 API 원본의 `Host`를 `127.0.0.1`로 확인합니다. 외부 Web 호스팅의 동일 출처 프록시는 `/api/v1/web/*`를 `https://ai-web-api.wmenc.co.kr`의 같은 경로로 전달하도록 검증합니다. [Cloudflare 원본 Host 설정](https://developers.cloudflare.com/tunnel/reference/origin-parameters/#httphostheader)
4. 호스팅 검증 주소에서 `/`의 정적 페이지 200, `/api/v1/web/user/context`의 미인증 JSON 401, 승인 세션의 200을 확인합니다. `/api/v1/web/*` 규칙을 SPA 기본 경로보다 먼저 처리하고, 메서드·본문·`Authorization`·NDJSON을 보존하며 응답 캐시를 제외합니다. 실제 사진·동영상 크기, 스트리밍 및 응답 시간은 공개 전에 검증합니다. [Cloudflare 연결 제한](https://developers.cloudflare.com/fundamentals/reference/connection-limits/)

## 5. 실제 로그인 및 권한 검증

기존 승인 계정으로 Web UI에 로그인합니다. 현재 Web 로그인 폼은 이메일·비밀번호를 사용합니다. 소셜 로그인으로만 가입한 사용자의 브라우저 로그인 경로는 Web 정식 배포 전 별도 확인이 필요합니다. Core의 전체 계정 허용 스위치는 유효한 프로젝트 세션을 받은 뒤의 접근 범위를 정합니다. 첫 운영 점검은 현재 허용 목록에서 실행합니다.

정상 로그인으로 얻은 승인된 Supabase **액세스 토큰**을 사용할 수 있으면 로컬 대화형 터미널에서 다음을 실행합니다. HTTPS 비인증 점검이 통과한 후에만 입력을 요청합니다. 숨김 입력을 통해 받은 토큰은 해당 HTTPS 원본에만 전송하고, 도구는 본인 UUID 일치, 날짜 JSON, 모델 NDJSON의 첫 delta·완료 시간과 종료 판정만 표시합니다. 브라우저로 테스트할 때는 Web의 기존 **연결 상태**와 **테스트 정보**를 사용할 수 있습니다.

```powershell
& $corePy -m scripts.check_web_operations --https-url https://ai-web-api.wmenc.co.kr --signed-in
# 같은 출처 Web이 200으로 준비된 이후
& $corePy -m scripts.check_web_operations --https-url https://ai.wmenc.co.kr --site --signed-in
```

실제 Supabase 데이터의 RLS는 인테리어마켓 프로젝트 설정이 있는 운영자 터미널에서 두 승인 계정으로 검사합니다. 계정별 위치·설정 데이터가 본인에게 보이는지 먼저 확인합니다. 도구는 일반 고객 토큰으로 `user_regions`와 `user_region_settings`를 교차 조회하고 로컬 Core의 권한을 따로 확인합니다. 등록된 집의 소유권은 Web에서 본인 집 조회와 승인된 A/B 테스트로 별도 확인합니다. 공개 HTTPS 컨텍스트 검사와 실제 DB RLS 검사는 둘 다 확인을 남깁니다. [Core 계정 검사](../README.md#두-실계정의-인증접근-권한-검증) · [Supabase RLS](https://supabase.com/docs/guides/database/postgres/row-level-security)

```powershell
$marketEnv = Read-Host '인테리어마켓 로컬 .env 경로'
& $corePy -m scripts.verify_supabase_accounts --market-env $marketEnv
```

| 검증 | 통과 조건 |
| --- | --- |
| 인증 | A/B 각각 본인 컨텍스트 200, 로그아웃 및 잘못된·만료된·다른 프로젝트 세션 401, 허용 목록 모드의 미승인 계정 403 |
| 데이터 소유권 | A/B는 본인 집과 설정만 읽으며 반대 계정의 비공개 레코드는 보이지 않음. `company_access`는 `unverified` |
| 일반 기능 | JSON과 NDJSON, 동일 대화의 후속 질문, 웹·이미지·상품 검색, 허용한 위치의 주변 검색. 도구 상태 및 `completion_status` 확인 |
| 전문 A/S | 기존 Market과 별도로 Web 전문 분석에서 텍스트와 개인정보 없는 사진·짧은 동영상, 안전 안내, 추가 확인 질문을 검증. 기존 본인 완료 분석으로 주변 업체 조회 |
| 두 계정과 스트림 | 승인된 격리 환경에서 429 및 `Retry-After`, 느린 모델 응답의 첫 delta, 취소 뒤 슬롯 반환과 다음 정상 요청 확인 |

## 6. 자원, 상태와 로그

RTX 5060 Ti 8GB 기준 Core 모델 슬롯을 `WM_AI_MAX_CONCURRENT_CHATS=1`, Market 대기열을 `AS_AI_MAX_PENDING_JOBS=2`로 시작합니다. 웹의 기본 동시 요청은 계정당 `2`, 시간 창은 `30회/60초`입니다. 여러 Core 워커와 인스턴스는 각자 슬롯·계정별 제한을 보유합니다. 이전 A/S 워커가 같은 Ollama를 쓰면 Core의 슬롯으로 워커 요청까지 제어할 수 없습니다. 증상이 확인되면 Ollama 런타임의 `OLLAMA_NUM_PARALLEL`, 로드 모델 수와 대기 상황을 조사한 뒤 별도 유지보수 시간에 조정합니다. [Ollama 동시 실행과 메모리](https://docs.ollama.com/faq#how-does-ollama-handle-concurrent-requests)

```powershell
nvidia-smi --query-gpu=utilization.gpu,memory.used,memory.total,temperature.gpu --format=csv
ollama ps
Get-PSDrive -PSProvider FileSystem | Select-Object Name,Used,Free
Get-ScheduledTaskInfo -TaskName $coreTask | Select-Object LastRunTime,LastTaskResult
Get-Content -LiteralPath (Join-Path $logDir 'core.log') -Tail 40
```

`--log-dir`을 사용하면 최대 10 MiB인 Core 로그를 현재 파일과 백업 5개로 순환합니다. UTC 시각, 등록된 경로 이름, 메서드, 상태 코드, 전송 결과와 시간을 기록하고 예상치 못한 예외에는 예외 타입만 남깁니다. HTTP 원문 경로·쿼리·주소·본문·JWT는 기록하지 않습니다. 기존 A/S 분석 ID와 상태 로그는 장애 추적에 쓰며 운영자만 읽습니다. `delivery=sent`는 HTTP 전송이 끝났다는 뜻입니다. AI 생성 완료는 NDJSON `done`의 `completion_status`로 확인합니다.

모니터는 로컬 Core `/health`, SearXNG `/healthz` 및 공개 `/api/v1/web/user/context` 미인증 401을 개별 신호로 사용합니다. 예를 들어 1분 간격으로 3회 연속 실패하면 알리고 429, 5xx, 인증 오류, 콜백 실패와 GPU·디스크 여유를 함께 확인합니다. `/health`는 Ollama 연결 검사까지 수행하므로 Ollama 쪽 일시 장애만으로 Core를 재시작하지 않습니다. Core 작업 종료·컨테이너 종료·서비스 프로세스 실패는 각 관리자에서 복구하고, 프로세스가 살아 있는 상태의 응답 정지는 로그를 확보해 원인을 조사합니다.

## 7. 배포, 롤백, 백업

1. 검증된 정확한 Git 커밋으로 릴리스를 만들고 SHA-256과 배포 이력을 보관합니다. Windows에서 기존과 다른 릴리스 폴더에 풀고 Python 가상환경·`pip check`, FFmpeg 및 전체 회귀 검사를 수행합니다. `.env`는 승인된 비밀 저장소에서 복원하고 ACL을 확인합니다. 현재 릴리스 및 대기 중인 A/S 작업은 유지합니다. [설치 및 해시 확인 명령](windows-as-cutover.md#1-windows에-배포-파일-풀기)
2. 포트 8101이 비어 있는지 확인합니다. 첫 PowerShell에서 아래 블록을 실행합니다. 두 번째 PowerShell에서는 같은 블록의 첫 세 줄로 검증용 폴더를 지정하고 `& $nextPy -m scripts.check_deployment --port 8101 --running`으로 확인합니다. 운영과 GPU를 공유하므로 모델 생성 시험은 승인된 조용한 시간에 순차 실행합니다.

```powershell
$nextDir = (Resolve-Path -LiteralPath (Read-Host '검증을 마친 신규 Core 폴더')).Path
$nextPy = Join-Path $nextDir '.venv\Scripts\python.exe'
Set-Location -LiteralPath $nextDir
& $nextPy -m unittest discover -s tests
if ($LASTEXITCODE -ne 0) { throw '회귀 검사 실패' }
& $nextPy -m scripts.check_deployment --port 8101
if ($LASTEXITCODE -ne 0) { throw '신규 Core 사전 검사 실패' }
& $nextPy -m app --port 8101
```

3. 신규 후보 서버를 종료하고 활성 운영 분석이 완료된 뒤, 승인된 작업의 실행 경로를 바꿉니다. 아래 `$coreArgs`는 포트 8100과 승인된 로그 경로를 사용합니다. 전환 직전의 폴더, 실행 경로, 해시와 작업 이름을 남깁니다.

```powershell
$previousAction = (Get-ScheduledTask -TaskName $coreTask).Actions
$nextAction = New-ScheduledTaskAction -Execute $nextPy -Argument $coreArgs -WorkingDirectory $nextDir
Stop-ScheduledTask -TaskName $coreTask -ErrorAction Stop
Set-ScheduledTask -TaskName $coreTask -Action $nextAction -ErrorAction Stop | Out-Null
Start-ScheduledTask -TaskName $coreTask -ErrorAction Stop
Set-Location -LiteralPath $nextDir
& $nextPy -m scripts.check_deployment --port $corePort --running
& $nextPy -m scripts.check_web_operations --https-url https://ai-web-api.wmenc.co.kr
```

로컬 상태, 공개 API, 인증·스트림 또는 Market 접수·완료에서 회귀가 발생하면 같은 작업의 실행 경로를 직전 릴리스로 되돌립니다. 작업 계정 또는 운영 환경을 바꾸지 않는 같은 포트의 Core 배포에서는 Cloudflare와 Supabase의 주소를 기존대로 사용합니다. 새 Core가 접수한 분석은 로그로 확인하고 실패·만료 이후 앱에서 재시도합니다. 기존 A/S 워커로 별도 전환해야 할 경우에는 승인 후 [Market 워커 롤백](windows-as-cutover.md#6-운영-전환과-롤백)의 `AS_AI_BACKEND_URL` 복구 절차를 사용합니다.

```powershell
if ((Get-ScheduledTask -TaskName $coreTask).State -eq 'Running') {
    Stop-ScheduledTask -TaskName $coreTask -ErrorAction Stop
}
Set-ScheduledTask -TaskName $coreTask -Action $previousAction -ErrorAction Stop | Out-Null
Start-ScheduledTask -TaskName $coreTask -ErrorAction Stop
Set-Location -LiteralPath $coreDir
& $corePy -m scripts.check_deployment --port $corePort --running
```

백업에는 현재·직전 Core 배포본과 체크섬, 보호된 환경 설정, 검토 가이드, SearXNG Compose·설정·볼륨, Ollama 모델 태그와 저장 경로, 작업 정의, Cloudflare 원본 매핑을 포함합니다. 비밀값과 터널 자격 증명은 승인된 암호화 저장소에 별도로 보관합니다. 장애 시 Windows 리스너, 컨테이너·Ollama 상태, Core 로컬 상태, HTTPS, 인증, Market 콜백 순으로 복구합니다. Supabase 대시보드에서 현재 백업과 복구 범위를 확인합니다. DB 백업과 Storage의 실제 파일은 별도로 복구 계획을 세웁니다. [Supabase 백업 범위](https://supabase.com/docs/guides/platform/backups)

Core 작업의 인수가 이 가이드의 포트와 로그 경로처럼 비밀값을 포함하지 않는지 확인한 뒤 작업 정의를 보관합니다. 복구 준비 시 별도 폴더에 이전 릴리스를 풀어 해시와 설정 접근을 확인한 후 루프백 점검을 수행합니다.

```powershell
$backupDir = (Resolve-Path -LiteralPath (Read-Host '접근이 제한된 백업 폴더')).Path
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
Export-ScheduledTask -TaskName $coreTask | Set-Content -LiteralPath (Join-Path $backupDir "core-task-$stamp.xml") -Encoding Unicode
$releaseZip = (Resolve-Path -LiteralPath (Read-Host '현재 릴리스 ZIP 경로')).Path
(Get-FileHash -Algorithm SHA256 -LiteralPath $releaseZip).Hash |
    Set-Content -LiteralPath (Join-Path $backupDir "core-release-$stamp.sha256") -Encoding Ascii
```

## Web 정식 배포 판정

`ai.wmenc.co.kr`에 기존 프론트엔드 서비스가 연결돼 있으면 해당 배포를 먼저 점검합니다. 새 호스팅이 필요하면 기존 웹 운영 계정의 별도 Render Web Service를 후보로 사용합니다. 고정한 Web 커밋에서 `npm ci`, `npm run lint`, `npm run build`를 통과한 `dist/`를 서비스하고 전용 `/api/v1/web/*` 프록시를 둡니다. Cloudflare Pages를 사용한다면 정적 `dist/`와 Pages Functions의 서버 측 프록시를 함께 검증합니다. 호스팅 주소에서 검증을 마치고 도메인 변경 승인을 받은 뒤 `ai.wmenc.co.kr`을 연결합니다. [Render Web Services](https://render.com/docs/web-services) · [Cloudflare Pages Functions](https://developers.cloudflare.com/pages/functions/) · [Web API 계약](web-ai-api.md)
