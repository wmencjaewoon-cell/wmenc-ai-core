import uvicorn


if __name__ == "__main__":
    uvicorn.run(
        "app.main:app",
        host="127.0.0.1",
        port=8100,
        workers=1,
        proxy_headers=False,
        access_log=False,
    )
