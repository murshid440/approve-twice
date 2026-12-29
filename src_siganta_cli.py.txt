"""Command line interface. Exit codes: 0 ok, 1 finding, 2 usage/store error."""
from __future__ import annotations
import argparse,json,sys,tempfile
from dataclasses import asdict
from pathlib import Path
from .core import ApprovalGate,SqliteStore
from .doctor import diff_graph_specs,inspect_file
def _print(data, as_json):
    print(json.dumps(data,indent=2,sort_keys=True) if as_json else data)
def demo(naive:bool=False)->dict:
    if naive:
        # Illustrative simulation, executed for real: approval is a bare
        # boolean, so a double-click / replayed resume runs the refund
        # function once per replay. This is the failure the gate prevents;
        # it is not library code protecting anything.
        calls=[]
        def naive_refund():
            calls.append("refunded"); return "refunded"
        approved=True
        for _replay in range(2):
            if approved: naive_refund()
        return {"mode":"naive","refunds":len(calls),
                "message":"Illustrative simulation: bare-boolean approval, "
                          "double-click executed the refund twice."}
    with tempfile.TemporaryDirectory() as td:
        gate=ApprovalGate(SqliteStore(Path(td)/"approvals.db"))
        payload={"tool":"refund","amount_gbp":500,"order":"demo-1"}
        rec=gate.propose(tenant_id="demo",thread_id="thread-1",interrupt_id="int-1",tool="refund",payload=payload,requester="agent")
        decisions=[gate.decide(rec.approval_id,approve=True,actor="alice").kind,gate.decide(rec.approval_id,approve=True,actor="bob").kind]
        calls=[]
        def refund(key): calls.append(key); return "refunded"
        first=gate.execute_once(rec.approval_id,payload=payload,thread_id="thread-1",interrupt_id="int-1",tenant_id="demo",fn=refund)
        replay=gate.execute_once(rec.approval_id,payload=payload,thread_id="thread-1",interrupt_id="int-1",tenant_id="demo",fn=refund)
        changed=dict(payload,amount_gbp=5000)
        try:
            gate.execute_once(rec.approval_id,payload=changed,thread_id="thread-1",interrupt_id="int-1",tenant_id="demo",fn=refund); changed_result="executed"
        except Exception as exc: changed_result=type(exc).__name__
        return {"mode":"protected","refunds":len(calls),"decisions":decisions,"first":first.kind,"replay":replay.kind,"changed_payload":changed_result,"idempotency_key":first.record.idempotency_key}
def main(argv=None)->int:
    try: sys.stdout.reconfigure(encoding="utf-8",errors="replace")
    except Exception: pass
    p=argparse.ArgumentParser(prog="siganta",description="Siganta: single-use human approvals for AI agents.")
    sub=p.add_subparsers(dest="cmd",required=True)
    d=sub.add_parser("demo"); d.add_argument("--naive",action="store_true"); d.add_argument("--json",action="store_true")
    doc=sub.add_parser("doctor"); doc.add_argument("file"); doc.add_argument("--json",action="store_true")
    dif=sub.add_parser("diff"); dif.add_argument("old"); dif.add_argument("new"); dif.add_argument("--json",action="store_true")
    ins=sub.add_parser("inspect"); ins.add_argument("approval_id"); ins.add_argument("--db",required=True); ins.add_argument("--json",action="store_true")
    args=p.parse_args(argv)
    try:
        if args.cmd=="demo":
            result=demo(args.naive); _print(result,args.json); return 0
        if args.cmd=="doctor":
            result=inspect_file(args.file); _print(result,args.json); return 1 if result["findings"] else 0
        if args.cmd=="diff":
            result=diff_graph_specs(json.loads(Path(args.old).read_text(encoding="utf-8")),json.loads(Path(args.new).read_text(encoding="utf-8"))); _print(result,args.json); return 1 if result["warnings"] else 0
        gate=ApprovalGate(SqliteStore(args.db)); rec=gate.inspect(args.approval_id)
        data=asdict(rec); data["status"]=rec.status.value; _print(data,args.json); return 0
    except Exception as exc:
        print(f"error: {exc}",file=sys.stderr); return 2
if __name__=="__main__": raise SystemExit(main())
