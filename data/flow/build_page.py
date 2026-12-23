"""把 traces.json 注入 page_template.html，生成单文件离线的回放页。

用法：
    ./.venv/Scripts/python.exe ../data/flow/build_page.py
（在 backend 目录下执行；也可以在任意目录执行，路径都是相对的脚本自身位置）
"""

from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
TEMPLATE = HERE / "page_template.html"
TRACES = HERE / "traces.json"
OUT = HERE / "请求流转全景图.html"


def main() -> None:
    data = json.loads(TRACES.read_text(encoding="utf-8"))
    html = TEMPLATE.read_text(encoding="utf-8")
    if "__TRACES_JSON__" not in html:
        raise SystemExit("模板里找不到 __TRACES_JSON__ 占位符")
    payload = json.dumps(data, ensure_ascii=False, default=str)
    # 防止 JSON 里的 </script> 提前结束脚本块
    payload = payload.replace("</script>", "<\\/script>")
    OUT.write_text(html.replace("__TRACES_JSON__", payload), encoding="utf-8")
    print(f"已生成 {OUT}（{OUT.stat().st_size / 1024:.1f} KB，{len(data['scenarios'])} 个场景）")


if __name__ == "__main__":
    main()
