"""离线检查项目组件库或指定目录。"""

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from autocad_mcp.component_validation import validate_library  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description="离线检查 AutoCAD 组件库元数据。")
    parser.add_argument("--library", default=None, help="组件库绝对路径，默认使用项目 components 目录。")
    parser.add_argument("--json", action="store_true", dest="as_json", help="输出机器可读 JSON。")
    args = parser.parse_args()

    root = Path(args.library) if args.library else Path(__file__).resolve().parents[1] / "components"
    report = validate_library(root)
    if args.as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        state = "通过" if report["valid"] else "失败"
        print(f"组件库校验{state}：{report['dwg_count']} 个 DWG，{report['sidecar_count']} 个元数据文件，"
              f"{report['component_count']} 个组件。")
        for issue in report["errors"] + report["warnings"]:
            print(f"[{issue['severity']}] {issue['code']}：{issue['message']} [{issue['path']}]")
    return 0 if report["valid"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
