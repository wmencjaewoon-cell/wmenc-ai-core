import argparse

import uvicorn

DEFAULT_PORT = 8100


def listen_port(value: str) -> int:
    try:
        port = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("포트는 1~65535 사이의 정수여야 합니다.") from None
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("포트는 1~65535 사이의 정수여야 합니다.")
    return port


def main() -> None:
    parser = argparse.ArgumentParser(description="루프백에서 WM AI Core를 실행합니다.")
    parser.add_argument("--port", type=listen_port, default=DEFAULT_PORT)
    args = parser.parse_args()
    uvicorn.run(
        "app.main:app",
        host="127.0.0.1",
        port=args.port,
        workers=1,
        proxy_headers=False,
        access_log=False,
    )


if __name__ == "__main__":
    main()
