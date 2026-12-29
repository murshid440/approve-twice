"""Read-only checkpoint export doctor. Counts only; values never echoed."""
from __future__ import annotations
import json,re
from collections import Counter
from pathlib import Path
from typing import Any
PATTERNS={"email":re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"),"bearer_token":re.compile(r"(?i)bearer\s+[A-Za-z0-9._-]{12,}"),"api_key_like":re.compile(r"(?i)(sk|pk|api[_-]?key)[-_][A-Za-z0-9_-]{12,}"),"uk_postcode":re.compile(r"\b[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}\b")}
def inspect_checkpoint(data:Any)->dict[str,Any]:
    keys=Counter(); types=Counter(); patterns=Counter(); strings=0; total_bytes=0
    def walk(v:Any)->None:
        nonlocal strings,total_bytes
        types[type(v).__name__]+=1
        if isinstance(v,dict):
            for k,item in v.items(): key=str(k); key=key if not any(p.search(key) for p in PATTERNS.values()) else "<redacted-key>"; keys[key]+=1; walk(item)
        elif isinstance(v,list):
            for item in v: walk(item)
        elif isinstance(v,str):
            strings+=1; total_bytes+=len(v.encode())
            for name,pat in PATTERNS.items():
                if pat.search(v): patterns[name]+=1
    walk(data)
    findings=[]
    if patterns: findings.append({"severity":"warning","code":"PATTERN_MATCH","message":"Pattern matches found; this is not proof of PII or secrets. Review before sharing.","counts":dict(patterns)})
    if total_bytes>1_000_000: findings.append({"severity":"warning","code":"LARGE_STRINGS","message":"Export contains over 1 MB of string data; check retention and checkpoint growth."})
    return {"read_only":True,"key_counts":dict(sorted(keys.items())),"type_counts":dict(sorted(types.items())),"string_count":strings,"string_bytes":total_bytes,"pattern_match_counts":dict(patterns),"findings":findings}
def inspect_file(path:str|Path)->dict[str,Any]:
    return inspect_checkpoint(json.loads(Path(path).read_text(encoding="utf-8")))
def diff_graph_specs(old:dict[str,Any],new:dict[str,Any])->dict[str,Any]:
    """Heuristic deploy warnings. This cannot prove paused threads resume."""
    def nodes(s): return set(s.get("nodes",[]))
    def keys(s): return set(s.get("state_keys",[]))
    def tools(s): return dict(s.get("tools",{}))
    warnings=[]
    for n in sorted(nodes(old)-nodes(new)): warnings.append({"severity":"high","code":"NODE_REMOVED","message":f"Node {n!r} removed/renamed; paused threads may not resume."})
    for k in sorted(keys(old)-keys(new)): warnings.append({"severity":"high","code":"STATE_KEY_REMOVED","message":f"State key {k!r} removed."})
    for t,v in sorted(tools(old).items()):
        if t not in tools(new): warnings.append({"severity":"high","code":"TOOL_REMOVED","message":f"Tool {t!r} removed; pending approvals must be invalidated."})
        elif tools(new)[t]!=v: warnings.append({"severity":"medium","code":"TOOL_VERSION_CHANGED","message":f"Tool {t!r} version changed; pending approvals should be re-requested."})
    if old.get("interrupt_nodes")!=new.get("interrupt_nodes"): warnings.append({"severity":"medium","code":"INTERRUPT_MOVED","message":"Interrupt placement changed; golden-resume test paused checkpoints before deploy."})
    return {"heuristic":True,"safe_to_deploy":None,"warnings":warnings,"next_step":"Resume exported golden checkpoints on the new graph in CI; a spec diff alone is not proof."}
