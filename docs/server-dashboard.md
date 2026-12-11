# 서버 PC 데이터 저장·표시 프로그램 (we-dashboard)

서버 PC(Windows, 유선 192.168.1.10)에서 브로커(Pi 3B+, 192.168.1.100:1883)의 센서 데이터를 받아
**MariaDB**에 저장하고, 브라우저로 여는 **로컬 웹 대시보드**로 보여 줍니다.

```
[AWE-20 WE-0001..] --Wi-Fi--> [Pi 3B+ Mosquitto] --유선 1883--> [서버 PC: aegis_server] --> MariaDB
                                                                     └-> http://서버PC주소:28000/ (사무실 망 PC·휴대폰, 로그인)
```

## 1. 하는 일

| 기능 | 내용 |
|---|---|
| 수신 | `aegis/sensor/+/data`, `/status`, `/resp` 구독 (계정 `server`, ACL 읽기 전용 + cmd 쓰기). 계측 장소마다 브로커가 있으면 `brokers` 목록의 브로커마다 따로 접속하고, 데이터에 장소(`site`)를 함께 저장 |
| 저장 | MariaDB `readings`(원본 JSON + 수위·alarm·person), `events`(상태·경보·응답), `devices`(최신값·이름·위치), `settings`(화면 설정) |
| 경보 | 수위 4단계 **관심 30 / 주의 50 / 경계 100 / 심각 150 mm, 값 이상(>=)** (사용자 결정 2026-12-11). 화면 '설정'에서 공통값과 장비별 값을 바꿈. 그 밖에 offline, 3분 넘게 수신 끊김, 센서 `alarm`, `person` |
| 화면 | 현황(장비 카드), 지도(브이월드, 단계별 색), 그래프(값 선택, 경보선), 보고서(장비·기간별 현재/최고/최저, 수위 추이, 일별 요약), 기록(경보 발생/해제, 상태), CSV 내려받기, 설정. 휴대폰 화면 지원 |
| 로그인 | 관리자 `aegis`(보기+설정 변경), 보기 전용 `user1`. 비밀번호는 해시로 DB `settings`에 저장, 로그인 유지 30일 |
| 보관 | 원본 365일 뒤 자동 삭제 (`retention_days`, 0이면 삭제 안 함) |

단계 색: 관심 파랑, 주의 노랑, 경계 주황, 심각 빨강, 정상 초록, 연결 확인 회색.
아직 원격 명령(cmd) 보내기 기능은 없습니다.

## 2. 처음 설치 (서버 PC, 한 번만)

유선 192.168.1.x 망에는 인터넷이 없으므로 설치 파일 받기와 `pip install`은 인터넷이 되는 망(사무실 Wi-Fi 등)에서 합니다.

### 2-1. Python

* Python 3.11 이상 설치 (설치 화면에서 "Add python.exe to PATH" 선택). PC에 이미 있으면 `py --version`으로 확인 [확인 필요]

### 2-2. MariaDB

1. MariaDB 공식 사이트에서 Windows용 MSI(장기 지원 버전) 설치 [버전 확인 필요]. root 비밀번호를 정하고, "Install as service"를 켭니다.
   다른 PC에서 DB에 접속할 일이 없으면 "Enable access from remote machines for 'root' user"는 끕니다.
2. `config\mariadb-init.example.sql`을 `config\mariadb-init.sql`로 복사하고(이 이름은 git 제외), `CHANGE_ME`를 `aegis` 계정 비밀번호로 바꿉니다.
3. PowerShell에서 실행 (MariaDB 폴더 이름의 버전 숫자는 실제 설치에 맞게):

```powershell
cd W:\we-dashboard
& "C:\Program Files\MariaDB 11.4\bin\mysql.exe" -u root -p -e "source config/mariadb-init.sql"
```

표는 프로그램이 처음 실행될 때 만듭니다.

### 2-3. 프로그램

```powershell
cd W:\we-dashboard
py -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy config\server.example.yaml config\server.yaml
notepad config\server.yaml     # mqtt.password(server 계정), db.password(aegis 계정), web.admin_password·user1_password 채우기
```

`web.admin_password`(관리자 `aegis`)와 `web.user1_password`(보기 전용 `user1`)는 계정이 DB에 **처음 만들어질 때만** 쓰입니다(8자 이상 권장).
비워 두면 프로그램이 무작위 비밀번호를 정해 `config\initial_passwords.txt`에 적습니다(git 제외). 로그인한 뒤 '설정 → 계정 비밀번호'에서 바꾸고 그 파일은 지우세요.

`config/server.yaml`과 `config/mariadb-init.sql`은 비밀번호가 들어가므로 `.gitignore`에 들어 있습니다.
커밋 전 `git status`로 이 파일들이 목록에 없는지 확인하세요.

### 2-4. 계측 장소(브로커)가 여럿일 때

사용자 결정(2026-12-11): 계측 장소마다 브로커가 있고, 대시보드가 **브로커마다 직접 접속**합니다(브로커끼리 잇는 브리지는 쓰지 않음).
`server.yaml`에 `brokers:` 목록을 적습니다(`config/server.example.yaml` 예시). 없으면 `mqtt:` 하나를 `site1`으로 씁니다.

* `id`: 장소 구분 키(영문·숫자·`_-`, 16자). DB `readings.site`, `devices.site`에 저장되므로 정한 뒤에는 바꾸지 않습니다.
* `name`: 화면에 보이는 장소 이름. 현황 화면은 장소별로 묶어 보여 주고, 위쪽 표시는 "브로커 1/2 연결 · 끊김: 2호 계측장소"처럼 나옵니다.
* `client_id`: 브로커마다 달라야 합니다(겹치면 설정 오류로 시작하지 않음). 안 적으면 `mqtt.client_id-장소id`.
* 비밀번호는 브로커마다 적습니다. 적지 않은 값(포트, 계정, 토픽 접두어 등)은 `mqtt:` 값을 따릅니다.
* 서버 PC에서 다른 장소 브로커까지 길이 있어야 합니다(같은 망, VPN 등) [장소별 망 구성 확인 필요].
* 장비 ID(`WE-0001` 등)는 모든 장소에서 겹치지 않게 정합니다. 같은 ID가 다른 장소에서 들어오면 기록 탭에 "장소 변경"이 남고 로그에 경고가 나옵니다.

## 3. 실행

`run_server.bat`를 두 번 누르면 실행되고 브라우저가 열립니다. 또는:

```powershell
cd W:\we-dashboard
$env:PYTHONPATH = "src"
.venv\Scripts\python -m aegis_server -c config\server.yaml --open
```

정상 로그:

```
INFO aegis_server: 대시보드: http://127.0.0.1:28000/  (DB: MariaDB 127.0.0.1:3306/aegis)
INFO aegis_server.collector: 브로커 접속됨 192.168.1.100:1883
```

| 증상 | 확인 |
|---|---|
| `MariaDB 접속 실패` | MariaDB 서비스 실행 여부, `db.password`, 2-2 계정 생성 |
| `브로커 접속 실패: Not authorized` | `mqtt.password`(Pi `mosquitto_passwd`의 server 계정) |
| 화면 위 "브로커 끊김" | Pi 전원·유선, Pi 방화벽이 192.168.1.10의 1883 허용하는지 (RaspberryPi_MQTT 저장소 `docs/wifi-test-steps.md` 4-5) |
| `웹 포트 … 를 열 수 없습니다` | 28000을 쓰는 다른 프로그램. `web.port` 변경 |

같은 `client_id`(기본 `server-pc`)로 두 개를 띄우면 브로커가 서로 끊습니다. 하나만 실행하세요.

## 4. 화면 사용

* **설정 → 수위 경보 기준:** 공통 행이 모든 장비에 적용됩니다. 장비 행은 비워 두면 공통값, 숫자를 넣으면 그 장비만 다르게. 관심 ≤ 주의 ≤ 경계 ≤ 심각 순서가 아니면 저장되지 않습니다. 칸을 비우면 그 단계는 판정하지 않습니다. 바꾼 값은 MariaDB `settings` 표에 저장되고 `server.yaml` 값보다 우선합니다.
* **설정 → 장비 정보·위치:** 이름, 위도, 경도(소수, 예 37.5665 / 126.9780), 메모. 아직 데이터가 없는 장비도 ID로 미리 추가할 수 있습니다.
* **설정 → 지도(브이월드):** 인증키와 지도 종류(Base, white, midnight, Hybrid, Satellite)를 넣고 저장.
* **로그인:** 처음 화면에서 아이디와 비밀번호를 넣습니다. 보기 전용 `user1`은 '설정' 탭이 보이지 않고 값을 바꿀 수 없습니다. 같은 IP에서 5번 틀리면 5분 동안 막힙니다.
* **설정 → 계정 비밀번호:** 관리자가 `aegis`, `user1` 비밀번호를 바꿉니다. 바꾼 계정으로 로그인해 있던 기기는 다시 로그인해야 합니다.
* **보고서:** 장비와 시작일~종료일(한국 시간, 끝 날짜 포함)을 고르면 현재·최고·최저 수위, 수위 추이 그래프, 날짜별 요약(측정 수, 평균, 중앙값, 최고, 최저)을 보여 줍니다. 그래프를 누르거나 마우스를 올리면 그 시각의 값이 나옵니다. 측정이 많으면 그래프는 구간마다 최고·최저 점만 그려 봉우리를 놓치지 않게 하고, 표와 숫자는 모든 측정으로 계산합니다. 기간은 1년 이내.
* **기록 → CSV:** 날짜 범위(한국 시간, 끝 날짜 포함)와 장비를 골라 내려받기. Excel에서 한글이 깨지지 않게 BOM을 붙입니다.

## 5. 브이월드 지도

* 브이월드 오픈API 인증키가 필요합니다. 발급 때 서비스 URL(사용 주소) 등록 조건이 있으며 `http://127.0.0.1:28000` 같은 로컬 주소가 허용되는지 [확인 필요].
* 지도 타일 주소: `https://api.vworld.kr/req/wmts/1.0.0/{인증키}/{종류}/{z}/{y}/{x}.{png|jpeg}` (y, x 순서). Base 외 종류 이름과 Satellite의 jpeg 형식은 [확인 필요].
* 타일은 인터넷에서 받습니다. **서버 PC가 유선 시험망(인터넷 없음)에만 연결되어 있으면 배경 지도가 나오지 않고**, 위치 점과 좌표 표만 표시됩니다. 화면 위 안내 문구로 알려 줍니다.
* 인증키는 `server.yaml`의 `map.vworld_key` 또는 화면에서 넣고, 화면 값(MariaDB 저장)이 우선합니다. 저장소에는 올라가지 않습니다.

## 6. 사무실 망의 다른 PC·휴대폰에서 보기

사용자 결정(2026-12-11): **같은 사무실 망(Wi-Fi) 안에서만** 접속합니다. 공유기 포트 개방 등 외부 인터넷 공개는 하지 않습니다.

1. `config\server.yaml`의 `web.host`를 `0.0.0.0`으로 두고 프로그램을 다시 시작합니다 (`127.0.0.1`이면 서버 PC에서만 열림).
2. 서버 PC의 사무실 망 IP를 확인합니다: PowerShell `ipconfig` → 사무실 Wi-Fi(또는 유선) 어댑터의 IPv4 주소 (2026-12-11 확인: 사무실 Wi-Fi 192.168.219.212, 유선 192.168.1.10은 센서·브로커 시험망). 공유기에서 이 PC에 IP를 고정(DHCP 예약)해 두면 주소가 바뀌지 않습니다.
3. 관리자 PowerShell에서 방화벽 규칙을 추가합니다. `RemoteAddress`는 사무실 망 대역으로 좁힙니다 (사무실 망: Wi-Fi `192.168.219.0/24`와 유선 `192.168.1.0/24`, 사용자 결정 2026-12-11).

```powershell
New-NetFirewallRule -DisplayName "aegis 대시보드 28000 (사무실 망)" -Direction Inbound -Protocol TCP -LocalPort 28000 `
  -Action Allow -Profile Any -RemoteAddress 192.168.219.0/24,192.168.1.0/24
```

4. 휴대폰을 사무실 Wi-Fi에 연결하고 브라우저에서 `http://서버PC주소:28000/` 을 엽니다. 홈 화면에 추가하면 앱처럼 쓸 수 있습니다.

규칙 이름은 서버 PC에 실제로 만든 이름(`aegis 대시보드 28000 (사무실 망)`)을 씁니다. 허용 대역 확인·변경·일시 중지:

```powershell
Get-NetFirewallRule -DisplayName "aegis 대시보드 28000 (사무실 망)" | Get-NetFirewallAddressFilter
Set-NetFirewallRule -DisplayName "aegis 대시보드 28000 (사무실 망)" -RemoteAddress 192.168.219.0/24,192.168.1.0/24,10.0.0.0/24   # 대역 추가 예
Disable-NetFirewallRule -DisplayName "aegis 대시보드 28000 (사무실 망)"                                        # 다시 이 PC만
```

**외부(인터넷)에 나중에 열 때** (사용자 결정 2026-12-11: 지금은 막아 둠): 방화벽 규칙만 넓히지 말고 먼저 ① HTTPS 적용(역방향 프록시 등), ② 관리자·user1 비밀번호를 길게 변경, ③ 공유기 포트 개방 대신 VPN이나 터널 검토 [방식 결정 필요]. 이 세 가지 뒤에 허용 대역을 바꿉니다.

참고: 접속은 HTTP(암호화 없음)입니다. 같은 망 안에서만 쓰는 조건으로 정했고, 외부에 열 때는 HTTPS를 먼저 넣어야 합니다.
규칙은 네트워크 프로필(공용·개인)과 관계없이 적용되고, 허용 대역으로만 제한합니다. 그 밖의 주소는 Windows 기본 정책(인바운드 차단)으로 막힙니다.

## 7. 시험 (개발용)

```bash
pip install -r requirements.txt pytest
# MariaDB 시험 DB가 있으면 (시험마다 그 DB의 표를 비우므로 운영 DB 금지):
AEGIS_TEST_DB=127.0.0.1:3306:aegis_test:비밀번호:aegis_test python -m pytest tests
```

`AEGIS_TEST_DB`가 없으면 DB가 필요한 시험은 건너뜁니다.
