import argparse
from pathlib import Path

import uvicorn
from uvicorn.config import LOGGING_CONFIG

from app.operations import OperationsFormatter

DEFAULT_PORT = 8100


def listen_port(value: str) -> int:
    try:
        port = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("포트는 1~65535 사이의 정수여야 합니다.") from None
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("포트는 1~65535 사이의 정수여야 합니다.")
    return port


def logging_config(log_dir: Path | None) -> dict:
    log_config = {
        **LOGGING_CONFIG,
        "loggers": {
            **LOGGING_CONFIG["loggers"],
            "app.as_analysis": {"handlers": ["default"], "level": "INFO", "propagate": False},
        },
    }
    if log_dir is not None:
        log_dir.mkdir(parents=True, exist_ok=True)
        log_config["formatters"] = {
            **log_config["formatters"],
            "operations": {"()": OperationsFormatter, "format": "%(asctime)sZ %(levelname)s %(name)s %(message)s",
                           "datefmt": "%Y-%m-%dT%H:%M:%S"},
        }
        log_config["handlers"] = {
            **log_config["handlers"],
            "default": {**log_config["handlers"]["default"], "formatter": "operations"},
            "operations_file": {"class": "logging.handlers.RotatingFileHandler", "formatter": "operations",
                                "filename": str(log_dir / "core.log"), "encoding": "utf-8",
                                "maxBytes": 10 * 1024 * 1024, "backupCount": 5},
            "discard": {"class": "logging.NullHandler"},
        }
        monitored = {"handlers": ["default", "operations_file"], "level": "INFO", "propagate": False}
        quiet = {"handlers": ["discard"], "propagate": False}
        log_config["loggers"].update({
            "uvicorn": monitored, "app.as_analysis": monitored, "app.operations": monitored,
            "httpx": quiet, "httpcore": quiet,
        })
    else:
        log_config["loggers"]["app.operations.memory"] = {"handlers": ["default"], "level": "INFO", "propagate": False}
    return log_config


def main() -> None:
    parser = argparse.ArgumentParser(description="루프백에서 WM AI Core를 실행합니다.")
    parser.add_argument("--port", type=listen_port, default=DEFAULT_PORT)
    parser.add_argument("--log-dir", type=Path, help="운영용 순환 로그를 저장할 디렉터리")
    args = parser.parse_args()
    uvicorn.run(
        "app.main:app",
        host="127.0.0.1",
        port=args.port,
        workers=1,
        proxy_headers=False,
        access_log=False,
        log_config=logging_config(args.log_dir),
    )


if __name__ == "__main__":
    main()
