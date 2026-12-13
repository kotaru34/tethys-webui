"""Explicit opt-in synthetic probe against an administrator-specified local API.
No system prompt, private data, or response text is printed.
"""
import argparse,json,os,time,urllib.request,urllib.error
from urllib.parse import urlsplit
def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--base-url",required=True);p.add_argument("--model",required=True)
    p.add_argument("--max-tokens",type=int,default=128);p.add_argument("--timeout",type=float,default=90)
    a=p.parse_args()
    u=urlsplit(a.base_url)
    if u.scheme not in ("http","https") or not u.hostname or u.username or u.password or u.query or u.fragment:
        p.error("Use an explicit API base URL without credentials or query parameters")
    headers={"Content-Type":"application/json"}
    if os.environ.get("NINFER_PROBE_API_KEY"):headers["Authorization"]="Bearer "+os.environ["NINFER_PROBE_API_KEY"]
    results=[]
    for effort in ("none","low","medium","xhigh"):
        body={"model":a.model,"messages":[{"role":"user","content":"Synthetic test: What is 2+3? Answer with the number."}],
              "reasoning_effort":effort,"max_tokens":a.max_tokens,"stream":False,"temperature":0}
        req=urllib.request.Request(a.base_url.rstrip("/")+"/chat/completions",data=json.dumps(body).encode(),headers=headers)
        t=time.monotonic();result={"effort":effort}
        try:
            with urllib.request.urlopen(req,timeout=a.timeout) as response:
                data=json.load(response);result["status"]=response.status
            choice=(data.get("choices") or [{}])[0];message=choice.get("message") or {}
            result.update({"finish_reason":choice.get("finish_reason"),"reasoning_present":bool(message.get("reasoning_content") or message.get("reasoning")),
                           "answer_present":bool(message.get("content")),"usage":{k:v for k,v in (data.get("usage") or {}).items() if k in ("prompt_tokens","completion_tokens","total_tokens","completion_tokens_details")}})
        except urllib.error.HTTPError as e:result["status"]=e.code
        except (OSError,ValueError) as e:result["error_type"]=type(e).__name__
        result["seconds"]=round(time.monotonic()-t,3);results.append(result)
    print(json.dumps(results,indent=2))
    if any(r.get("status")!=200 for r in results):raise SystemExit(1)
if __name__=="__main__":main()
