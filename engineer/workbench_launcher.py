"""Run the local agent and Next.js together in a Windows background task."""

import argparse
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import time
from urllib.request import urlopen


ENGINEER = Path(__file__).resolve().parent
DATA = ENGINEER / ".data"
STATUS = DATA / "workbench-startup.json"
STOP_REQUEST = DATA / "workbench-stop"


def write_status(state, **details):
    pending = STATUS.with_suffix(".pending")
    pending.write_text(json.dumps({"state": state, "supervisorPid": os.getpid(), **details}), encoding="utf-8")
    pending.replace(STATUS)


def check_ports(*ports):
    for port in ports:
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", port))


def wait_for(url, processes, *, as_json=False, timeout=90):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for name, process in processes.items():
            if process.poll() is not None:
                raise RuntimeError(f"{name} exited with code {process.returncode}. See workbench-{name}.log.")
        try:
            with urlopen(url, timeout=5) as response:
                return json.load(response) if as_json else None
        except (OSError, ValueError):
            time.sleep(0.5)
    raise RuntimeError(f"{url} did not become ready.")


def stop_children(processes):
    for name, process in reversed(tuple(processes.items())):
        if process.poll() is not None:
            continue
        if name == "agent":
            # Windows venv python.exe may forward to a second Python process.
            # Never terminate the backend tree: it can own interactive CAD sessions.
            query = (
                f"Get-CimInstance Win32_Process -Filter 'ParentProcessId={process.pid}' "
                "| Where-Object { $_.Name -eq 'python.exe' -and "
                "$_.CommandLine -match ' -m uvicorn agent_backend:app ' } "
                "| ForEach-Object { Stop-Process -Id $_.ProcessId -ErrorAction SilentlyContinue }"
            )
            subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", query],
                           creationflags=subprocess.CREATE_NO_WINDOW, capture_output=True, check=False)
            if process.poll() is None:
                process.terminate()
        elif name == "web":
            # Next dev starts a separate server process.
            subprocess.run(["taskkill.exe", "/PID", str(process.pid), "/T", "/F"],
                           creationflags=subprocess.CREATE_NO_WINDOW, capture_output=True, check=False)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--node", required=True)
    parser.add_argument("--config-dir", type=Path, required=True)
    parser.add_argument("--web-port", type=int, required=True)
    parser.add_argument("--agent-port", type=int, required=True)
    args = parser.parse_args()
    DATA.mkdir(exist_ok=True)
    processes = {}

    def launch(name, argv, env):
        with (DATA / f"workbench-{name}.log").open("wb") as log:
            processes[name] = subprocess.Popen(
                argv, cwd=ENGINEER, env=env, stdin=subprocess.DEVNULL, stdout=log,
                stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW,
            )

    try:
        next_cli = ENGINEER / "node_modules" / "next" / "dist" / "bin" / "next"
        if not next_cli.is_file():
            raise FileNotFoundError("Next.js dependencies are missing in this worktree.")
        check_ports(args.web_port, args.agent_port)
        web = f"http://127.0.0.1:{args.web_port}"
        agent = f"http://127.0.0.1:{args.agent_port}"
        config = args.config_dir
        env = {**os.environ, "AGENT_API_KEY": secrets.token_hex(32), "ENGINEER_AGENT_URL": agent + "/chat",
               "PYTHONUTF8": "1", "NEXT_TELEMETRY_DISABLED": "1", "NODE_ENV": "development"}
        env.setdefault("PROTOTYPE_NEXT_DIR", ".next")
        local_profiles = ENGINEER / ".env.agent.local"
        if not local_profiles.is_file():
            env.setdefault("ENGINEER_AGENT_ENV_FILE", str(config / ".env.agent.local"))
        local_connections = DATA / "connections"
        if not (local_connections / "storage.key").is_file():
            env.setdefault("CONNECTION_DATA_DIR", str(config / ".data" / "connections"))
        write_status("starting", web=web, agent=agent)
        launch("agent", [sys.executable, "-m", "uvicorn", "agent_backend:app",
                         "--host", "127.0.0.1", "--port", str(args.agent_port)], env)
        backend = wait_for(agent + "/health", processes, as_json=True)
        launch("web", [args.node, str(next_cli), "dev", "--hostname", "127.0.0.1", "--port", str(args.web_port)], env)
        wait_for(web + "/", processes)
        models = wait_for(web + "/api/connections", processes, as_json=True).get("presets", [])
        if sorted(models) != sorted(backend["models"]):
            raise RuntimeError("The web app does not see the same model profiles as the agent.")
        write_status("ready", web=web, agent=agent, models=models)
        while all(process.poll() is None for process in processes.values()):
            if STOP_REQUEST.is_file() and STOP_REQUEST.read_text(encoding="ascii").strip() == str(os.getpid()):
                STOP_REQUEST.unlink()
                stop_children(processes)
                write_status("stopped")
                return 0
            time.sleep(1)
        exited = next(name for name, process in processes.items() if process.poll() is not None)
        raise RuntimeError(f"{exited} exited. See workbench-{exited}.log.")
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        write_status("failed", error=str(exc))
        return 1
    finally:
        stop_children(processes)


if __name__ == "__main__":
    sys.exit(main())
