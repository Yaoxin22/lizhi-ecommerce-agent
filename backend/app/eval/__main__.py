"""评测命令行入口。

    python -m app.eval probe                        # 打印评测库真值，核对评测集期望值
    python -m app.eval validate                     # 评测集自检
    python -m app.eval run --variant all            # 跑三个变体
    python -m app.eval run --variant multi --cases B01,B02
    python -m app.eval report                       # 生成 HTML 报告
    python -m app.eval summary                      # 打印指标汇总 JSON
"""

from __future__ import annotations

import argparse
import json
import sys

from . import cases as case_mod
from . import dbguard, groundtruth, report, runner


def _main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(prog="python -m app.eval", description="小栗 Agent 评测")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("probe", help="打印评测快照库的关键真值")
    sub.add_parser("validate", help="评测集自检（数量 / ID / 类别 / 占位符）")
    sub.add_parser("summary", help="打印三变体指标汇总 JSON")

    p_run = sub.add_parser("run", help="跑评测")
    p_run.add_argument("--variant", default="multi",
                       choices=["multi", "single", "multi_noverify", "all"])
    p_run.add_argument("--suite", default="main",
                       choices=["main", "memory", "mine", "all"],
                       help="main=80 条主评测集；memory=长期记忆专项；"
                            "mine=你自己设计的用例（app/eval/cases_mine.py）；all=主集+记忆")
    p_run.add_argument("--cases", default=None, help="只跑指定用例，逗号分隔，如 B01,B02")
    p_run.add_argument("--limit", type=int, default=None, help="只跑前 N 条")
    p_run.add_argument("--force", action="store_true", help="重跑已完成的用例")

    p_rep = sub.add_parser("report", help="生成 HTML 报告")
    p_rep.add_argument("--out", default=None, help="输出路径，默认 data/eval/report.html")

    args = parser.parse_args()
    case_mod.validate()
    from . import cases_mine
    cases_mine.check()

    if args.cmd == "validate":
        print(f"评测集自检通过：主集 {len(case_mod.ALL_CASES)} 条，"
              f"记忆专项 {len(case_mod.MEMORY_CASES)} 条，"
              f"自设计 {len(cases_mine.MY_CASES)} 条")
        print(json.dumps(case_mod.distribution(), ensure_ascii=False))
        return

    if args.cmd == "probe":
        groundtruth.probe(verbose=True)
        return

    if args.cmd == "summary":
        print(report.summary_json())
        return

    if args.cmd == "report":
        path = report.generate(out_path=None if not args.out else __import__("pathlib").Path(args.out))
        print(f"报告已生成：{path}")
        return

    # ---- run ----
    only = [x for x in (args.cases or "").split(",") if x.strip()] or None
    pool = runner.select_cases(args.suite, only, args.limit)
    if not pool:
        print("没有匹配的用例")
        return

    dbguard.build_snapshot()
    names = (["multi", "single", "multi_noverify"] if args.variant == "all" else [args.variant])
    for name in names:
        variant = runner.VARIANTS[name]
        print(f"\n=== {name} · {variant.label} · {len(pool)} 条 ===", flush=True)
        runner.run_variant(variant, pool, force=args.force)

    print("\n全部跑完。生成报告：python -m app.eval report")


if __name__ == "__main__":
    _main()
