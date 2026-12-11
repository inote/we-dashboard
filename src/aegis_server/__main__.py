"""실행: PYTHONPATH=src python -m aegis_server -c config/server.yaml"""
from __future__ import annotations

import argparse
import logging
import signal
import sys
import webbrowser

from . import config as config_mod
from .collector import Collector
from .store import Store
from .web import DashboardServer


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="aegis_server", description="센서 데이터 저장·표시 (서버 PC)")
    ap.add_argument("-c", "--config", default="config/server.yaml")
    ap.add_argument("--open", action="store_true", help="시작 후 브라우저로 대시보드 열기")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    log = logging.getLogger("aegis_server")

    try:
        cfg = config_mod.load(args.config)
    except (OSError, config_mod.ConfigError, TypeError, ValueError) as e:
        log.error("설정 파일 오류: %s", e)
        return 2
    for b in cfg.brokers:
        log.info("브로커 [%s] %s: %s:%s (client_id %s)", b.id, b.name, b.host, b.port, b.client_id)
        if b.username and not b.password:
            log.warning("[%s] MQTT 비밀번호가 없습니다 (server.yaml)", b.id)

    try:
        store = Store(cfg.db)
    except Exception as e:  # pymysql.err.OperationalError 등
        log.error("MariaDB 접속 실패 (%s@%s:%s/%s): %s", cfg.db.user, cfg.db.host, cfg.db.port,
                  cfg.db.database, e)
        return 4
    collector = Collector(cfg, store)
    try:
        web = DashboardServer(cfg, store, collector.info, collector.check_alarms)
    except OSError as e:
        log.error("웹 포트 %s:%s 를 열 수 없습니다: %s", cfg.web.host, cfg.web.port, e)
        return 3
    if web.auth.generated:
        # 처음 만든 계정의 비밀번호를 server.yaml 옆 파일에 적음 (git 제외, 로그에는 남기지 않음)
        from pathlib import Path
        pf = Path(args.config).resolve().parent / "initial_passwords.txt"
        with open(pf, "a", encoding="utf-8") as f:
            for user, pw in web.auth.generated.items():
                f.write(f"{user}\t{pw}\n")
        log.warning("로그인 계정을 처음 만들었습니다. 비밀번호: %s (로그인 후 '설정'에서 바꾸고 이 파일은 지우세요)", pf)
    web.start()
    url = f"http://{'127.0.0.1' if cfg.web.host in ('0.0.0.0', '') else cfg.web.host}:{web.port}/"
    log.info("대시보드: %s  (DB: MariaDB %s:%s/%s)", url, cfg.db.host, cfg.db.port, cfg.db.database)
    collector.start()
    if args.open:
        webbrowser.open(url)

    signal.signal(signal.SIGTERM, lambda *_: collector.stop_event.set())
    try:
        collector.run_monitor()
    except KeyboardInterrupt:
        pass
    finally:
        collector.stop()
        web.stop()
        store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
