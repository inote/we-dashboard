# we-dashboard

AWE-20 지표면수위센서의 데이터를 **서버 PC**에서 받아 **MariaDB**에 저장하고, 브라우저로 여는 **로컬 웹 대시보드**로 보여 주는 프로그램입니다.
(2026-12-11 `inote/RaspberryPi_MQTT`의 `server-dashboard` 브랜치에서 별도 저장소로 분리)

```
[AWE-20 WE-0001..] --Wi-Fi--> [Pi 3B+ Mosquitto 192.168.1.100] --유선 1883--> [서버 PC: aegis_server] --> MariaDB
                                                                                   └-> http://서버PC주소:28000/ (사무실 망, 로그인)
```

* 브로커·게이트웨이(라즈베리파이) 쪽: `inote/RaspberryPi_MQTT`
* 센서 펌웨어: `inote/AWE-20`

## 주요 기능

* 수신: `aegis/sensor/+/{data,status,resp}` (브로커 계정 `server`). 계측 장소마다 브로커가 있으면 브로커마다 접속하고 장소를 함께 저장
* 저장: MariaDB 표 `readings`, `events`, `devices`, `settings` (처음 실행 때 자동 생성)
* 경보: 수위 4단계 **관심 30 / 주의 50 / 경계 100 / 심각 150 mm, 값 이상(>=)**. 화면에서 공통값·장비별 값 변경. offline, 수신 끊김, 센서 alarm·person
* 화면: 현황, 지도(브이월드, 장비 위도·경도 입력), 그래프, 보고서(장비·기간별), 기록, CSV 내려받기, 설정. 휴대폰 화면 지원
* 로그인: 관리자 `aegis`(설정 변경 가능), 보기 전용 `user1`. 사무실 망 안의 PC·휴대폰에서 접속

## 폴더 구성

```
src/aegis_server/
  __main__.py      실행 진입점
  collector.py     MQTT 수신, 경보 변화 감시, 보관 기간 지난 데이터 삭제
  store.py         MariaDB 저장·조회
  alarms.py        경보 판정 (수위 4단계 등)
  auth.py          로그인 계정·세션 (비밀번호 해시)
  report.py        보고서 계산 (현재·최고·최저, 일별 요약)
  config.py        설정 파일 읽기
  web.py           웹 API, 화면 파일 제공
  static/          화면 (index.html, login.html, app.js, app.css, vendor/leaflet)
config/
  server.example.yaml        설정 예시 (server.yaml 로 복사, git 제외)
  mariadb-init.example.sql   MariaDB 데이터베이스·계정 만들기
docs/
  server-dashboard.md        설치·실행·사용 안내
  research_notes/            연구노트 (template.md 형식, 작업마다 한 편)
tests/test_server.py         시험 (MariaDB 시험 DB가 있으면 DB 시험도 실행)
run_server.bat               Windows 실행
```

## 설치·실행

[docs/server-dashboard.md](docs/server-dashboard.md)를 따릅니다. 요약:

```powershell
cd W:\we-dashboard
py -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy config\server.example.yaml config\server.yaml   # 비밀번호 채우기 (git 제외)
run_server.bat
```

커밋 전 `git status`로 `config/server.yaml` 등 비밀번호가 든 파일이 없는지 확인하세요.

## 연구노트

모든 작업은 [docs/research_notes](docs/research_notes/)에 [템플릿](docs/research_notes/template.md) 형식으로 기록합니다.

- [제 001 호 (2026-12-11) 서버 PC 데이터 저장·표시 프로그램](docs/research_notes/001_2026-12-11_서버PC_저장표시_프로그램.md)
- [제 002 호 (2026-12-11) 별도 저장소 we-dashboard로 분리](docs/research_notes/002_2026-12-11_별도저장소_분리.md)
- [제 003 호 (2026-12-11) 휴대폰 화면, 기간 보고서, 로그인](docs/research_notes/003_2026-12-11_휴대폰화면_보고서_로그인.md)
- [제 004 호 (2026-12-11) 계측 장소별 여러 브로커 접속](docs/research_notes/004_2026-12-11_장소별_여러_브로커.md)
