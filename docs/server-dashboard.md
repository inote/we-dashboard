# 서버 PC 데이터 저장·표시 프로그램 (we-dashboard)

서버 PC(Windows, 유선 192.168.1.10)에서 브로커(Pi 3B+, 192.168.1.100:1883)의 센서 데이터를 받아
**MariaDB**에 저장하고, 브라우저로 여는 **로컬 웹 대시보드**로 보여 줍니다.

```
[AWE-20 WE-0001..] --Wi-Fi--> [Pi 3B+ Mosquitto] --유선 1883--> [서버 PC: aegis_server] --> MariaDB
                                                                     └-> http://127.0.0.1:8080/ (브라우저)
```

## 1. 하는 일

| 기능 | 내용 |
|---|---|
| 수신 | `aegis/sensor/+/data`, `/status`, `/resp` 구독 (계정 `server`, ACL 읽기 전용 + cmd 쓰기) |
| 저장 | MariaDB `readings`(원본 JSON + 수위·alarm·person), `events`(상태·경보·응답), `devices`(최신값·이름·위치), `settings`(화면 설정) |
| 경보 | 수위 4단계 **관심 30 / 주의 50 / 경계 100 / 심각 150 mm, 값 이상(>=)** (사용자 결정 2026-12-11). 화면 '설정'에서 공통값과 장비별 값을 바꿈. 그 밖에 offline, 3분 넘게 수신 끊김, 센서 `alarm`, `person` |
| 화면 | 현황(장비 카드), 지도(브이월드, 단계별 색), 그래프(값 선택, 경보선), 기록(경보 발생/해제, 상태), CSV 내려받기, 설정 |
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
notepad config\server.yaml     # mqtt.password(server 계정), db.password(aegis 계정) 채우기
```

`config/server.yaml`과 `config/mariadb-init.sql`은 비밀번호가 들어가므로 `.gitignore`에 들어 있습니다.
커밋 전 `git status`로 이 파일들이 목록에 없는지 확인하세요.

## 3. 실행

`run_server.bat`를 두 번 누르면 실행되고 브라우저가 열립니다. 또는:

```powershell
cd W:\we-dashboard
$env:PYTHONPATH = "src"
.venv\Scripts\python -m aegis_server -c config\server.yaml --open
```

정상 로그:

```
INFO aegis_server: 대시보드: http://127.0.0.1:8080/  (DB: MariaDB 127.0.0.1:3306/aegis)
INFO aegis_server.collector: 브로커 접속됨 192.168.1.100:1883
```

| 증상 | 확인 |
|---|---|
| `MariaDB 접속 실패` | MariaDB 서비스 실행 여부, `db.password`, 2-2 계정 생성 |
| `브로커 접속 실패: Not authorized` | `mqtt.password`(Pi `mosquitto_passwd`의 server 계정) |
| 화면 위 "브로커 끊김" | Pi 전원·유선, Pi 방화벽이 192.168.1.10의 1883 허용하는지 (RaspberryPi_MQTT 저장소 `docs/wifi-test-steps.md` 4-5) |
| `웹 포트 … 를 열 수 없습니다` | 8080을 쓰는 다른 프로그램. `web.port` 변경 |

같은 `client_id`(기본 `server-pc`)로 두 개를 띄우면 브로커가 서로 끊습니다. 하나만 실행하세요.

## 4. 화면 사용

* **설정 → 수위 경보 기준:** 공통 행이 모든 장비에 적용됩니다. 장비 행은 비워 두면 공통값, 숫자를 넣으면 그 장비만 다르게. 관심 ≤ 주의 ≤ 경계 ≤ 심각 순서가 아니면 저장되지 않습니다. 칸을 비우면 그 단계는 판정하지 않습니다. 바꾼 값은 MariaDB `settings` 표에 저장되고 `server.yaml` 값보다 우선합니다.
* **설정 → 장비 정보·위치:** 이름, 위도, 경도(소수, 예 37.5665 / 126.9780), 메모. 아직 데이터가 없는 장비도 ID로 미리 추가할 수 있습니다.
* **설정 → 지도(브이월드):** 인증키와 지도 종류(Base, white, midnight, Hybrid, Satellite)를 넣고 저장.
* **기록 → CSV:** 날짜 범위(한국 시간, 끝 날짜 포함)와 장비를 골라 내려받기. Excel에서 한글이 깨지지 않게 BOM을 붙입니다.

## 5. 브이월드 지도

* 브이월드 오픈API 인증키가 필요합니다. 발급 때 서비스 URL(사용 주소) 등록 조건이 있으며 `http://127.0.0.1:8080` 같은 로컬 주소가 허용되는지 [확인 필요].
* 지도 타일 주소: `https://api.vworld.kr/req/wmts/1.0.0/{인증키}/{종류}/{z}/{y}/{x}.{png|jpeg}` (y, x 순서). Base 외 종류 이름과 Satellite의 jpeg 형식은 [확인 필요].
* 타일은 인터넷에서 받습니다. **서버 PC가 유선 시험망(인터넷 없음)에만 연결되어 있으면 배경 지도가 나오지 않고**, 위치 점과 좌표 표만 표시됩니다. 화면 위 안내 문구로 알려 줍니다.
* 인증키는 `server.yaml`의 `map.vworld_key` 또는 화면에서 넣고, 화면 값(MariaDB 저장)이 우선합니다. 저장소에는 올라가지 않습니다.

## 6. 다른 PC에서 보기 (선택)

기본은 이 PC에서만 열립니다(`web.host: 127.0.0.1`). 같은 망의 다른 PC에서 보려면 `web.host: 0.0.0.0`으로 바꾸고 Windows 방화벽에서 8080을 필요한 IP에만 허용하세요.
화면에 로그인 기능이 없으므로 그 망의 누구나 경보 기준을 바꿀 수 있습니다. 넓게 열기 전에 로그인 추가가 필요합니다.

## 7. 시험 (개발용)

```bash
pip install -r requirements.txt pytest
# MariaDB 시험 DB가 있으면 (시험마다 그 DB의 표를 비우므로 운영 DB 금지):
AEGIS_TEST_DB=127.0.0.1:3306:aegis_test:비밀번호:aegis_test python -m pytest tests
```

`AEGIS_TEST_DB`가 없으면 DB가 필요한 시험은 건너뜁니다.
