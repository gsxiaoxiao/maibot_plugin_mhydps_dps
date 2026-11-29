import asyncio, tempfile, time, unittest
from pathlib import Path
from unittest.mock import patch
from maibot_plugin_mhydps_dps.service import DPSService, is_admin
SEED = Path(__file__).resolve().parents[1]/"seed"/"teams_seed.json"
class NetworkPolicy(unittest.IsolatedAsyncioTestCase):
    async def test_default_concurrency_restart(self):
        with tempfile.TemporaryDirectory() as d, patch('maibot_plugin_mhydps_dps.service.random.uniform', return_value=120):
            s=DPSService(Path(d),SEED)
            self.assertEqual(s.refresh_interval,10800)
            self.assertGreater(s.due_at(),time.time()+110)
            calls=[]
            async def fetch():
                calls.append(1)
                await asyncio.sleep(0)
                return s.records
            s._fetch_remote=fetch
            await s.ensure_data()
            self.assertEqual(calls,[])
            s.next_sync_at=0
            await asyncio.gather(*(s.ensure_data(force=True) for _ in range(8)))
            self.assertEqual(calls,[1])
            self.assertGreater(s.due_at(),s.last_check_at+10800)
            restored=DPSService(Path(d),SEED)
            self.assertEqual(restored.due_at(),s.due_at())
            restored._fetch_remote=fetch
            await restored.ensure_data(force=True)
            self.assertEqual(calls,[1])
    async def test_backoff_persisted(self):
        with tempfile.TemporaryDirectory() as d:
            s=DPSService(Path(d),SEED)
            async def fail():
                s.blocked_until=time.time()+43200
                raise RuntimeError('HTTP 429')
            s._fetch_remote=fail
            await s.ensure_data(force=True)
            self.assertEqual(len(s.records),1939)
            self.assertIn('429',s.last_error)
            self.assertGreater(s.due_at(True),time.time()+43190)
            restored=DPSService(Path(d),SEED)
            self.assertEqual(restored.due_at(True),s.due_at(True))
    def test_whitelist(self):
        self.assertTrue(is_admin('123',['123','456']))
        self.assertFalse(is_admin('123',[]))
        self.assertFalse(is_admin('123','123'))
        self.assertFalse(is_admin(None,['None']))
    def test_retry_after(self):
        from email.utils import formatdate
        self.assertEqual(DPSService.retry_after('120'),120)
        self.assertGreater(DPSService.retry_after(formatdate(time.time()+600,usegmt=True)),590)
        self.assertEqual(DPSService.retry_after('invalid'),0)
        self.assertEqual(DPSService.retry_after('inf'),0)

    async def test_http_status_and_conditional(self):
        import json
        from unittest.mock import MagicMock
        class Response:
            def __init__(self,status,headers,body=''):
                self.status,self.headers,self.body=status,headers,body
            async def __aenter__(self): return self
            async def __aexit__(self,*args): pass
            async def text(self): return self.body
        with tempfile.TemporaryDirectory() as d:
            s=DPSService(Path(d),SEED)
            session=MagicMock()
            session.__aenter__.return_value=session
            with patch('aiohttp.ClientSession',return_value=session) as ctor:
                session.get.return_value=Response(200,{'ETag':'"abc"','Last-Modified':'Mon, 30 Nov 2026 00:00:00 GMT'},json.dumps(s.records))
                await s.ensure_data(force=True)
                self.assertEqual(s.validators['If-None-Match'],'"abc"')
                self.assertEqual(session.get.call_count,1)
                self.assertFalse(s.last_error)
                s.last_check_at=0
                session.get.return_value=Response(304,{})
                await s.ensure_data(force=True)
                self.assertEqual(ctor.call_args.kwargs['headers']['If-None-Match'],'"abc"')
                self.assertFalse(s.last_error)
                self.assertEqual(session.get.call_count,2)
                s.last_check_at=0
                session.get.return_value=Response(429,{'Retry-After':'50000'})
                await s.ensure_data(force=True)
                self.assertEqual(session.get.call_count,3)
                self.assertGreater(s.blocked_until,time.time()+49990)
                await s.ensure_data(force=True)
                self.assertEqual(session.get.call_count,3)
                s.last_check_at=s.blocked_until=0
                session.get.return_value=Response(403,{})
                await s.ensure_data(force=True)
                self.assertEqual(session.get.call_count,4)
                self.assertGreater(s.blocked_until,time.time()+21590)
                self.assertEqual(len(s.records),1939)
