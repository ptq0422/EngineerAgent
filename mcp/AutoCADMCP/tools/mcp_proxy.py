"""转发代理：8768 → 8765，逐行记录客户端与服务端的原始报文。

用法：启动后把 MCP 地址临时改成 http://127.0.0.1:8768/mcp，跑一次失败的流程。
日志会打出每个请求行、关键头、以及回包状态，能看出是"没发"还是"发了没回"。
"""
import asyncio
import time

LISTEN = ("127.0.0.1", 8768)
TARGET = ("127.0.0.1", 8765)
START = time.time()
INTEREST = (b"POST ", b"GET ", b"HTTP/1.1 ", b"event:", b"mcp-session-id", b"Accept", b"content-type", b"data: {\"jsonrpc")


def log(tag, text):
    print(f"[{time.time() - START:7.3f}s] {tag:4s} {text}", flush=True)


async def pump(reader, writer, tag):
    buffer = b""
    while True:
        try:
            chunk = await reader.read(4096)
        except Exception as error:
            log(tag, f"<读异常 {type(error).__name__}>")
            break
        if not chunk:
            log(tag, "<连接关闭>")
            break
        try:
            writer.write(chunk)
            await writer.drain()
        except Exception as error:
            log(tag, f"<写异常 {type(error).__name__}>")
            break
        buffer += chunk
        while b"\r\n" in buffer:
            line, buffer = buffer.split(b"\r\n", 1)
            stripped = line.strip()
            if any(key.lower() in stripped.lower() for key in INTEREST):
                log(tag, stripped[:220].decode("utf-8", "replace"))
    try:
        writer.close()
    except Exception:
        pass


async def handle(client_reader, client_writer):
    try:
        server_reader, server_writer = await asyncio.open_connection(*TARGET)
    except Exception as error:
        log("系统", f"连不上目标 {TARGET}: {error}")
        client_writer.close()
        return
    await asyncio.gather(
        pump(client_reader, server_writer, "→服务"),
        pump(server_reader, client_writer, "回包"),
    )


async def main():
    server = await asyncio.start_server(handle, *LISTEN)
    log("系统", f"代理已启动 {LISTEN[0]}:{LISTEN[1]} → {TARGET[0]}:{TARGET[1]}")
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
