"""Read-only, redacted inventory for a local SQLite-backed OWUI 0.14.0.
Run inside the existing container. No OWUI imports, DB migrations or HTTP calls.
Persisted keys are not necessarily effective settings when persistence is disabled.
"""
import hashlib,json,os,sqlite3,sys
from pathlib import Path
from urllib.parse import urlsplit

def parse(value,default=None):
    if isinstance(value,(dict,list,bool,int)):return value
    try:return json.loads(value)
    except (ValueError,TypeError):return default

def endpoint(value):
    if not isinstance(value,str):return None
    try:
        u=urlsplit(value)
        if u.scheme not in ("http","https") or not u.hostname:return None
        return {"scheme":u.scheme,"host":u.hostname,"port":u.port}
    except ValueError:return None

def grants(value):
    counts={}
    for g in value if isinstance(value,list) else []:
        if isinstance(g,dict):
            key=str(g.get("principal_type"))+":"+str(g.get("permission"))
            counts[key]=counts.get(key,0)+1
    return counts

def inventory(db):
    db.row_factory=sqlite3.Row
    tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    def select(sql,params=()):return [dict(r) for r in db.execute(sql,params)]
    def config(key):
        row=db.execute("SELECT value FROM config WHERE key=?",(key,)).fetchone()
        return parse(row[0]) if row else None
    report={"database":"sqlite","schema":"per-key config","warnings":[]}
    if not {"config","model","user"}.issubset(tables):
        raise ValueError("Unsupported database schema")
    columns={r[1] for r in db.execute("PRAGMA table_info(config)")}
    if not {"key","value"}.issubset(columns):raise ValueError("Unsupported config schema")
    report["role_counts"]=select('SELECT role,COUNT(*) AS count FROM "user" GROUP BY role')
    report["groups"]=select('SELECT g.id,g.name,g.parent_group_id,(SELECT COUNT(*) FROM group_member m WHERE m.group_id=g.id) AS members FROM "group" g') if {"group","group_member"}.issubset(tables) else []
    report["models"]=[]
    for row in select("SELECT id,name,base_model_id,is_active,params,meta FROM model"):
        meta=parse(row.pop("meta"),{}) or {}
        params=parse(row.pop("params"),{}) or {}
        model_grants=select("SELECT principal_type,permission FROM access_grant WHERE resource_type='model' AND resource_id=?",(row["id"],)) if "access_grant" in tables else []
        row.update({"tool_ids":meta.get("toolIds",[]),"filter_ids":meta.get("filterIds",[]),
                    "skill_count":len(meta.get("skillIds") or []),"knowledge_count":len(meta.get("knowledge") or []),
                    "capabilities":{k:v for k,v in (meta.get("capabilities") or {}).items() if type(v) is bool},
                    "control_keys":list((params.get("model_controls") or {}).keys()),
                    "thinking_parameter_keys":[k for k in ("reasoning_effort","enable_thinking","thinking_budget","chat_template_kwargs","custom_params") if k in params],
                    "grants":grants(model_grants)})
        report["models"].append(row)
    report["connections"]=[]
    for c in config("tool_server.connections") or []:
        info=c.get("info") or {};cfg=c.get("config") or {}
        report["connections"].append({"id":info.get("id"),"name":info.get("name"),"type":c.get("type"),
              "enabled":cfg.get("enable"),"endpoint":endpoint(c.get("url")),"grants":grants(cfg.get("access_grants"))})
    for table in ("tool","function"):
        if table in tables:
            cols={r[1] for r in db.execute("PRAGMA table_info("+table+")")}
            fields=[k for k in ("id","name","type","is_active","is_global") if k in cols]
            rows=select("SELECT "+",".join(fields+(["content"] if table=="tool" and "content" in cols else []))+" FROM "+table)
            for row in rows:
                content=row.pop("content",None)
                if isinstance(content,str):row["source_sha256"]=hashlib.sha256(content.encode()).hexdigest()
            report[table+"s"]=rows
    report["persisted_flags"]={k:config(k) for k in ("ui.enable_signup","ui.default_user_role","ui.default_models",
        "memories.enable","rag.embedding_engine","rag.embedding_model","ui.enable_community_sharing","auth.enable_api_keys")}
    report["embedding_endpoint"]=endpoint(config("rag.openai.api_base_url") or config("rag.ollama.base_url"))
    report["env"]={k:os.environ.get(k) for k in ("ENABLE_PERSISTENT_CONFIG","BYPASS_MODEL_ACCESS_CONTROL",
        "BYPASS_ADMIN_ACCESS_CONTROL","TETHYS_COMMUNITY_MODEL_ID","ENABLE_OLLAMA_API","ENABLE_OPENAI_API")}
    if "DATABASE_URL" in os.environ and not os.environ["DATABASE_URL"].startswith("sqlite"):
        report["warnings"].append("DATABASE_URL is not SQLite; do not treat this file as the active database.")
    return report

def main():
    path=Path(sys.argv[1] if len(sys.argv)>1 else "/app/backend/data/webui.db").resolve(strict=True)
    with sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=5) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        print(json.dumps(inventory(db),indent=2,ensure_ascii=False))
if __name__=="__main__":main()
