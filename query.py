"""Deterministic query parsing, alias resolution, ranking and output."""
import json
import re
import unicodedata
from pathlib import Path
from .service import rank_records

ALIASES = json.loads(Path(__file__).with_name("aliases.json").read_text(encoding="utf-8"))
def norm(s):
    return unicodedata.normalize("NFKC", str(s)).strip().casefold()

def resolve(token, records):
    names = set(ALIASES) | {m["charId"] for r in records for m in r["members"]}
    key = norm(token)
    exact = {n for n in names if norm(n) == key}
    if exact:
        return exact
    matches = {n for n, vals in ALIASES.items() if key in {norm(a) for a in vals}}
    if not matches:
        raise ValueError(f"未知角色或别名：{token}。请检查拼写。")
    if len(matches) > 1:
        raise ValueError(f"别名 {token} 有歧义：{'、'.join(sorted(matches))}，请使用原始 ID。")
    return matches

def integer(n, label, minimum=0, maximum=100000):
    if isinstance(n, bool):
        raise ValueError(f"{label}必须为整数")
    try:
        val=int(n)
        if float(n)!=val or not minimum <= val <= maximum:
            raise ValueError()
        return val
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{label}必须为 {minimum}~{maximum} 的整数") from None

def parse(text, records):
    """Single shared command grammar; whitespace separates conditions."""
    tokens = norm(text).split()
    action = "搜索"
    if tokens and tokens[0] in {"搜索","查询","排名","榜单","对比"}:
        action = tokens.pop(0)
    q = dict(ranking_type="normal", character="", exact_team=False, playstyle="all",
             life_star="all", min_gold=-1, max_gold=-1, limit=10, page=1)
    names, modes = [], set()
    for token in tokens:
        if token in {"普通","普通排名","普通榜","normal"}:
            modes.add("normal"); continue
        if token in {"大隐金","大隐金排名","限定金","hidden"}:
            modes.add("hidden"); continue
        if token in {"红玩","绿玩"}:
            val = "red" if token=="红玩" else "green"
            if q["playstyle"] not in {"all",val}: raise ValueError("红玩和绿玩条件冲突")
            q["playstyle"]=val; continue
        if token in {"带命星","不带命星"}:
            val="yes" if token=="带命星" else "no"
            if q["life_star"] not in {"all",val}: raise ValueError("命星条件冲突")
            q["life_star"]=val; continue
        if token in {"含宏","宏","宏分","仅宏"}:
            raise ValueError("宏分永久排除，不能查询。")
        if token=="排除宏": continue
        m=re.fullmatch(r"(?:前|top)(\d+)(?:名|条)?",token)
        if m:
            q["limit"]=integer(m[1],"每页条数",1,30); continue
        m=re.fullmatch(r"(?:第(\d+)页|页=(\d+)|page=(\d+))",token)
        if m:
            q["page"]=integer(next(v for v in m.groups() if v),"页码",1); continue
        # Naked numbers are counts only for the ranking command; other commands
        # treat them as aliases (77, 97, 123). Use 前10 for unambiguous counts.
        if token.isdigit() and action in {"排名","榜单"}:
            q["limit"]=integer(token,"每页条数",1,30); continue
        m=re.fullmatch(r"(恰好|正好|至少|至多|不超过)?(?:(普通金|限定金|金数|金)(<=|>=|≤|≥|=))?(\d+)(?:[-~～至](\d+))?(普通金|限定金|金)?(以内|以下|以上)?",token)
        if m and (m[2] or m[6]):
            pre,field,op,lo,hi,suffix,tail=m.groups()
            if field=="限定金" or suffix=="限定金": modes.add("hidden")
            if field=="普通金" or suffix=="普通金": modes.add("normal")
            lo=int(lo)
            if hi is not None: a,b=lo,int(hi)
            elif op=="=" or pre in {"恰好","正好"}: a=b=lo
            elif op in {">=","≥"} or pre=="至少" or tail=="以上": a,b=lo,-1
            else: a,b=-1,lo
            if a!=-1: q["min_gold"]=max(q["min_gold"],a)
            if b!=-1: q["max_gold"]=b if q["max_gold"]==-1 else min(q["max_gold"],b)
            continue
        if token.startswith("队伍="):
            q["exact_team"]=True; token=token[3:]
        elif token.startswith("角色="):
            token=token[3:]
        if not token: raise ValueError("角色不能为空")
        names.append(token)
    if len(modes)>1: raise ValueError("普通金和限定金口径冲突，请分开查询")
    if modes: q["ranking_type"]=next(iter(modes))
    q["character"]="+".join(names)
    validate(q,records)
    return action,q

def criteria(character, records):
    parts=[]
    for item in re.split(r"[+,、，\s]+",norm(character)):
        if not item: continue
        m=re.fullmatch(r"([0-6])命(.+)",item)
        if m: name,c=m[2],int(m[1])
        else:
            m=re.fullmatch(r"(.+?)([0-6])命",item)
            name,c=(m[1],int(m[2])) if m else (item,None)
        parts.append((next(iter(resolve(name,records))),c))
    if len(parts)>4: raise ValueError("一支队伍最多指定四名角色")
    if len({n for n,c in parts}) != len(parts): raise ValueError("角色条件重复")
    return parts

def validate(q, records):
    if q["ranking_type"] not in {"normal","hidden"}: raise ValueError("榜单口径必须是 normal 或 hidden")
    if q["playstyle"] not in {"all","red","green"}: raise ValueError("玩法条件无效")
    if q["life_star"] not in {"all","yes","no"}: raise ValueError("命星条件无效")
    q["min_gold"]=integer(q["min_gold"],"最低金数",-1)
    q["max_gold"]=integer(q["max_gold"],"最高金数",-1)
    q["limit"]=integer(q["limit"],"每页条数",1,30)
    q["page"]=integer(q["page"],"页码",1)
    if q["max_gold"]!=-1 and q["min_gold"]>q["max_gold"]: raise ValueError("最低金数不能超过最高金数")
    cs=criteria(q["character"],records)
    if q["exact_team"] and len(cs)!=4: raise ValueError("队伍= 必须指定四名不同角色")
    return cs

def search(records, character="", ranking_type="normal", playstyle="all", min_gold=-1,
           max_gold=-1, life_star="all", limit=10, page=1, exact_team=False):
    q=dict(character=character,ranking_type=ranking_type,playstyle=playstyle,min_gold=min_gold,
           max_gold=max_gold,life_star=life_star,limit=limit,page=page,exact_team=exact_team)
    cs=validate(q,records)
    field="limitcost" if ranking_type=="hidden" else "cost"
    matched=[]
    for r in rank_records(records):
        ms=r["members"]
        if exact_team and len(ms)!=4: continue
        if not all(any(m["charId"]==n and (c is None or m["constellation"]==c) for m in ms) for n,c in cs): continue
        if playstyle!="all" and bool(r["clean"]) != (playstyle=="green"): continue
        if life_star!="all" and bool(r["lvl"]) != (life_star=="yes"): continue
        if q["min_gold"]!=-1 and r[field]<q["min_gold"]: continue
        if q["max_gold"]!=-1 and r[field]>q["max_gold"]: continue
        matched.append(dict(r,_filtered_rank=len(matched)+1))
    offset=(q["page"]-1)*q["limit"]
    return matched[offset:offset+q["limit"]],len(matched)

def mode_name(q): return "大隐金排名（限定金口径）" if q["ranking_type"]=="hidden" else "普通排名（普通金口径）"

def summary(q,total,n,status):
    lo,hi=q["min_gold"],q["max_gold"]
    budget="不限金数" if lo==hi==-1 else (f"≤{hi}金" if lo==-1 else (f"≥{lo}金" if hi==-1 else f"{lo}～{hi}金"))
    play={"all":"红绿玩均可","red":"红玩","green":"绿玩"}[q["playstyle"]]
    star={"all":"命星不限","yes":"带命星","no":"不带命星"}[q["life_star"]]
    return (f"【{mode_name(q)}】\n{budget}｜{play}｜{star}\n"
            f"角色条件：{q['character'] or '不限'}{'（完整队伍）' if q['exact_team'] else ''}\n"
            f"DPS 降序｜排除宏｜共匹配 {total} 条｜第 {q['page']} 页（{n} 条）\n"
            f"数据状态：{status}\n"
            "全局排名按非宏完整排名池重建；命星暂按 lvl 字段判断。")

def render(r,mode,detail=True,sequence=None):
    name="、".join(f"{m['constellation']}命{m['charId']}" for m in r["members"])
    if len(r["members"])!=4: name+=f"（队伍不完整：{len(r['members'])}/4）"
    a=f"普通金：{r['cost']}金"+("（48金，推定满配）" if r["cost"]==48 else "")
    b=f"限定金：{r['limitcost']}金"
    lines=[f"本次第{sequence if sequence is not None else r['_filtered_rank']}条｜网站全局第{r['_rank']}名",
           f"DPS：{r['damage']:,}",f"队伍：{name}",
           (b+"｜"+a if mode=="hidden" else a+"｜"+b),
           ("绿玩" if r["clean"] else "红玩")+"｜"+("带命星" if r["lvl"] else "不带命星")]
    if detail:
        if r.get("info"): lines.append("备注："+r["info"])
        if r.get("video_url"): lines.append("视频："+r["video_url"])
    return "\n".join(lines)
