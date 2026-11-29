import unittest, json, asyncio, tempfile
from pathlib import Path
from maibot_plugin_mhydps_dps import query as q
from maibot_plugin_mhydps_dps.service import DPSService, normalize_payload, rank_records

SEED=Path(__file__).resolve().parents[1]/"seed"/"teams_seed.json"
DATA=normalize_payload(json.loads(SEED.read_text(encoding="utf-8")))
class Queries(unittest.TestCase):
    def run_query(self,text):
        _,params=q.parse(text,DATA)
        rows,total=q.search(DATA,**params)
        self.assertTrue(all("宏" not in "".join(r["tags"]) for r in rows))
        self.assertEqual([r["damage"] for r in rows],sorted([r["damage"] for r in rows],reverse=True))
        return rows,total
    def test_ranks(self):
        r=rank_records(DATA)
        self.assertEqual(r[0]["damage"],3129272)
        self.assertEqual(r[619]["damage"],594720)
        self.assertEqual(r[619]["limitcost"],12)
    def test_aliases(self):
        for name,aliases in q.ALIASES.items():
            for a in [name]+aliases: self.assertEqual(q.resolve(a,DATA),{name})
    def test_budget(self):
        self.assertEqual(self.run_query("搜索 普通 4金")[1],259)
        self.assertEqual(self.run_query("搜索 大隐金 2金")[1],138)
        self.assertEqual(self.run_query("搜索 火神 8金")[1],37)
        self.assertTrue(all(r["limitcost"]==0 for r in self.run_query("搜索 大隐金 0金")[0]))
        self.assertTrue(all(r["cost"]==4 for r in self.run_query("搜索 恰好4金")[0]))
    def test_page(self):
        r,_=self.run_query("搜索 普通 4~8金 前10 第2页")
        self.assertEqual(r[0]["_filtered_rank"],11)
        self.assertTrue(all(4<=x["cost"]<=8 for x in r))
    def test_character(self):
        r,_=self.run_query("搜索 97 前10")
        self.assertTrue(r)
        self.assertTrue(all(any(m["charId"]=="久岐忍" for m in x["members"]) for x in r))
        r,_=self.run_query("搜索 火神+班尼特 8金")
        self.assertTrue(r)
        self.assertTrue(all({"玛薇卡","班尼特"}<={m["charId"] for m in x["members"]} for x in r))
    def test_errors(self):
        for txt in ["搜索 宏","搜索 未知角色","搜索 8~4金","搜索 红玩 绿玩","搜索 普通 大隐金"]:
            with self.assertRaises(ValueError): q.parse(txt,DATA)
class Cache(unittest.IsolatedAsyncioTestCase):
    async def test_fallback_and_sync(self):
        with tempfile.TemporaryDirectory() as d:
            s=DPSService(Path(d),SEED)
            async def fail(): raise RuntimeError("mock HTTP 403")
            s._fetch_remote=fail
            await s.ensure_data(force=True)
            self.assertEqual(len(s.records),1939)
            self.assertIn("403",s.last_error)
            self.assertEqual(s.last_success_at,0)
            async def ok(): return DATA
            s._fetch_remote=ok
            s.last_check_at = s.blocked_until = 0
            await s.ensure_data(force=True)
            self.assertGreater(s.last_success_at,0)
            self.assertEqual(s.last_error,"")
if __name__=="__main__": unittest.main()
