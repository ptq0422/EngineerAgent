# Windows stdio 配置

两个服务各自使用独立的 Python 环境。从项目根目录执行下面的命令安装依赖。

```powershell
uv --directory mcp/AutoCADMCP sync --locked --python 3.12
uv --directory mcp/WpsMCP sync --locked --python 3.12
```

使用支持 `mcpServers` 的 Windows 客户端时，可将以下配置加入客户端设置。如果移动项目，请更新可执行文件路径。Windows 上应由能访问 AutoCAD 和 WPS 桌面会话的账户启动客户端。

```json
{
  "mcpServers": {
    "autocad": {
      "command": "C:/Users/ptq_0/Documents/ChatGPT/EngineerAgent/mcp/AutoCADMCP/.venv/Scripts/python.exe",
      "args": ["-m", "autocad_mcp.server", "--transport", "stdio"],
      "env": {
        "AUTOCAD_EXE": "D:/game/CAD2026/Autodesk/AutoCAD 2026/acad.exe"
      }
    },
    "wps": {
      "command": "C:/Users/ptq_0/Documents/ChatGPT/EngineerAgent/mcp/WpsMCP/.venv/Scripts/python.exe",
      "args": ["-m", "wps_mcp", "--transport", "stdio"]
    }
  }
}
```

stdio 通过子进程的标准输入和输出交换消息，无需监听端口。Docker 内的 Linux MCP 客户端无法用 stdio 直接启动这些 Windows 进程。如果现有容器版 openJiuwen 需要连接 Windows 服务，可以按各项目文档配置显式的 Streamable HTTP 入口。

- [AutoCADMCP](AutoCADMCP/README.md)
- [WpsMCP](WpsMCP/README.md)
