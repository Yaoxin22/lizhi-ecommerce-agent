import json, sys
path = sys.argv[1]
for line in open(path, encoding="utf-8"):
    line = line.strip()
    if not line.startswith("data: "):
        continue
    p = json.loads(line[6:])
    if p["event"] == "step":
        d = p["data"]
        tag = d.get("next") or d.get("name") or d.get("to") or ""
        print(f"  STEP {d.get('type'):20s} {str(tag)[:34]}")
    else:
        r = p["data"]
        print(f"  RESULT stopped={r['stopped_reason']} pending={len(r['pending'])} "
              f"tools={r['tool_calls']} handoffs={r['handoffs']} tokens={r['usage']['total_tokens']} "
              f"{r['latency_ms']}ms")
        print("  ANSWER:", (r["answer"] or "").replace("\n", " ")[:150])
        for pd in r["pending"]:
            im = pd.get("impact", {})
            print(f"  PENDING {pd.get('action_id')} {im.get('操作')} 金额={im.get('金额')}")
