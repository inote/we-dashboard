-- 서버 PC MariaDB 준비 (한 번만). 관리자(root)로 실행:
--   "C:\Program Files\MariaDB 11.4\bin\mysql.exe" -u root -p < config\mariadb-init.example.sql
--   (설치 폴더 이름의 버전 숫자는 실제 설치에 맞게 [확인 필요])
-- 실행 전에 아래 CHANGE_ME 를 실제 비밀번호로 바꾸고, 바꾼 파일은 저장소에 올리지 마세요.
-- 표(readings, events, devices, settings)는 프로그램이 처음 실행될 때 만듭니다.

CREATE DATABASE IF NOT EXISTS aegis CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

-- 프로그램이 같은 PC에서 접속하므로 localhost / 127.0.0.1 만 허용
CREATE USER IF NOT EXISTS 'aegis'@'localhost' IDENTIFIED BY 'CHANGE_ME';
CREATE USER IF NOT EXISTS 'aegis'@'127.0.0.1' IDENTIFIED BY 'CHANGE_ME';
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, INDEX, ALTER ON aegis.* TO 'aegis'@'localhost';
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, INDEX, ALTER ON aegis.* TO 'aegis'@'127.0.0.1';
FLUSH PRIVILEGES;
