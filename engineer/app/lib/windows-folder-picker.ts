import { execFile } from "node:child_process";
import { readFile, stat } from "node:fs/promises";
import { isAbsolute, resolve } from "node:path";
import { promisify } from "node:util";

const run = promisify(execFile);
let picking = false;

export class FolderPickerError extends Error {
  constructor(message: string, readonly status = 503) { super(message); }
}

export async function pickWindowsFolder(initial: string | null, signal: AbortSignal) {
  if (process.platform !== "win32" || !process.env.SystemRoot) {
    throw new FolderPickerError("请在运行工程工作台的 Windows 电脑上打开文件夹选择器。");
  }
  if (picking) throw new FolderPickerError("已有一个文件夹选择窗口，请先完成或取消。", 409);
  picking = true;
  try {
    const script = await readFile(resolve("select-output-folder.ps1"), "utf8");
    const shell = resolve(process.env.SystemRoot, "System32/WindowsPowerShell/v1.0/powershell.exe");
    const { stdout } = await run(shell, ["-NoProfile", "-STA", "-EncodedCommand", Buffer.from(script, "utf16le").toString("base64")], {
      env: { ...process.env, ENGINEER_PICKER_INITIAL: initial ?? "" },
      encoding: "utf8", windowsHide: true, timeout: 170_000, maxBuffer: 64_000, signal,
    });
    const path = stdout.trim();
    if (!path) return null;
    if (!isAbsolute(path) || !(await stat(path).catch(() => null))?.isDirectory()) {
      throw new FolderPickerError("所选目录已移动或当前账户无法访问，请重新选择。", 422);
    }
    return path;
  } catch (error) {
    if (error instanceof FolderPickerError) throw error;
    if ((error as { killed?: boolean }).killed && !signal.aborted) {
      throw new FolderPickerError("文件夹选择超时，请重新打开。", 408);
    }
    throw new FolderPickerError("无法打开 Windows 文件夹选择窗口，请确认工作台运行在 Windows 桌面会话中。");
  } finally {
    picking = false;
  }
}
