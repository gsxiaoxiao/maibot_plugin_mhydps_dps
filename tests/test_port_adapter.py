"""Offline adapter tests using a deliberately minimal SDK double, not real Host tests."""
import importlib
import logging
import sys
import tempfile
import time
import types
import unittest
import tomllib
from pydantic import BaseModel, Field
from pathlib import Path
from unittest.mock import patch


def load_adapter():
    sdk = types.ModuleType('maibot_sdk')
    sdk.MaiBotPlugin = type('MaiBotPlugin', (), {})
    sdk.PluginConfigBase = BaseModel
    sdk.Field = Field
    sdk.Command = sdk.Tool = lambda *a, **kw: (lambda fn: fn)
    sdk_types = types.ModuleType('maibot_sdk.types')
    sdk_types.ToolParameterInfo = lambda **kw: kw
    sdk_types.ToolParamType = types.SimpleNamespace(STRING='string')
    name = 'maibot_plugin_mhydps_dps.plugin'
    with patch.dict(sys.modules, {'maibot_sdk': sdk, 'maibot_sdk.types': sdk_types}):
        sys.modules.pop(name, None)
        return importlib.import_module(name)


class SendDouble:
    def __init__(self):
        self.texts, self.forwards = [], []
        self.forward_ok = True
    async def text(self, text, stream_id):
        self.texts.append((stream_id, text))
        return True
    async def forward(self, nodes, stream_id):
        self.forwards.append((stream_id, nodes))
        return self.forward_ok


class Adapter(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.module = load_adapter()
        self.directory = tempfile.TemporaryDirectory()
        self.p = self.module.create_plugin()
        self.p.config = self.module.DPSConfig()
        self.sender = SendDouble()
        async def get(key, default=None): return '123456'
        self.p.ctx = types.SimpleNamespace(paths=types.SimpleNamespace(data_dir=Path(self.directory.name)),
            logger=logging.getLogger('test-port'), send=self.sender, config=types.SimpleNamespace(get=get))
        await self.p.on_load()
        self.p.service.last_check_at = time.time()  # no external requests
    async def asyncTearDown(self):
        await self.p.on_unload()
        self.directory.cleanup()
    async def command(self, raw, user='111', stream='group1'):
        return await self.p.dps_command(stream_id=stream, raw_message='/dps '+raw,
            matched_groups={'query':raw}, message={'message_info':{'platform':'qq','user_info':{'user_id':user}}})
    async def test_help_forward(self):
        self.assertTrue((await self.command('帮助'))[0])
        self.assertEqual(len(self.sender.forwards[0][1]), 6)
        self.assertEqual(self.sender.forwards[0][1][0]['user_id'], '123456')
        self.assertFalse(self.sender.texts)
    async def test_forward_false_fallback(self):
        self.sender.forward_ok = False
        await self.command('帮助')
        self.assertEqual(len(self.sender.texts), 1)
        self.assertIn('避免刷屏', self.sender.texts[0][1])
        self.assertLess(len(self.sender.texts[0][1]), 100)
    async def test_top_level_identity_and_exact_node_shape(self):
        async def no_config(*args): raise AssertionError("should use route account")
        self.p.ctx.config.get = no_config
        await self.p.send({'stream_id':'group1','message':{'platform':'qq','account_id':'654321',
            'message_info':{'user_info':{'user_id':'111'}}}}, ['first','second'], forward=True)
        self.assertEqual(self.sender.forwards, [('group1',[
            {'user_id':'654321','user_nickname':'原神 DPS 查询','content':[{'type':'text','data':'first'}]},
            {'user_id':'654321','user_nickname':'原神 DPS 查询','content':[{'type':'text','data':'second'}]}])])
        self.assertFalse(self.sender.texts)
    async def test_forward_exception_no_spam(self):
        async def fail(*args): raise RuntimeError('adapter error')
        self.sender.forward = fail
        await self.command('排名 普通')
        self.assertEqual(len(self.sender.texts),1)
        self.assertIn('避免刷屏', self.sender.texts[0][1])
        self.assertEqual(len(self.p.recent[('group1','111')][1]),10)
    async def test_disabled_forward_no_spam(self):
        self.p.config.plugin.forward_results = False
        await self.command('排名 普通')
        self.assertEqual(len(self.sender.texts),1)
        self.assertLess(len(self.sender.texts[0][1]),100)
        self.assertFalse(self.sender.forwards)
    async def test_large_forward_single_card_preserves_all_blocks(self):
        blocks = [str(i) for i in range(62)]
        await self.p.send({'stream_id':'group1','message':{'platform':'qq','account_id':'654321'}}, blocks, forward=True)
        self.assertEqual(len(self.sender.forwards),1)
        nodes = self.sender.forwards[0][1]
        self.assertLessEqual(len(nodes),50)
        self.assertEqual('\n\n'.join(n['content'][0]['data'] for n in nodes).split('\n\n'),blocks)
        self.assertFalse(self.sender.texts)
    async def test_missing_platform_and_legacy_identity(self):
        await self.p.send({'stream_id':'group1','message':{'message_info':{'additional_config':{'platform_io_account_id':'876543'}}}}, ['test'], forward=True)
        self.assertEqual(self.sender.forwards[0][1][0]['user_id'],'876543')
        self.assertFalse(self.sender.texts)
    async def test_query_and_detail_isolation(self):
        await self.command('搜索 普通 4金 前3')
        self.assertEqual(len(self.p.recent[('group1','111')][1]),3)
        await self.command('详情 1', user='222')
        self.assertIn('没有对应', self.sender.texts[-1][1])
        await self.command('详情 1', stream='group2')
        self.assertIn('没有对应', self.sender.texts[-1][1])
        await self.command('详情 1')
        self.assertIn('查询时数据状态', self.sender.texts[-1][1])
    async def test_tool_no_send_and_unknown_identity(self):
        await self.command('搜索 普通 4金 前3')
        old = self.p.recent.copy()
        result = await self.p.search_mhydps_dps('搜索 火神 8金 前2',stream_id='group1',group_id='1')
        self.assertIn('未保存个人详情索引',result)
        self.assertEqual(old,self.p.recent)
        self.assertEqual(len(self.sender.forwards),1)
        self.assertFalse(self.sender.texts)
        result = await self.p.search_mhydps_dps('搜索 火神 8金 前2',stream_id='private',user_id='111')
        self.assertEqual(len(self.p.recent[('private','111')][1]),2)
        self.assertNotIn('未保存个人详情索引',result)
    async def test_status_and_errors(self):
        await self.command('状态')
        self.assertIn('1939',self.sender.texts[-1][1])
        await self.command('搜索 宏')
        self.assertIn('/dps 帮助',self.sender.texts[-1][1])
    async def test_manual_sync_and_throttle(self):
        calls=[]
        async def fetch():
            calls.append(True)
            return self.p.service.records
        self.p.service._fetch_remote=fetch
        await self.command('更新')
        self.assertEqual(calls, [])
        self.assertIn('仅插件管理员',self.sender.texts[-1][1])
        self.p.config.plugin.admin_qq = ['111']
        self.p.service.last_check_at = 0
        await self.command('更新')
        await self.command('更新')
        self.assertEqual(len(calls),1)
        self.assertIn('最短60分钟',self.sender.texts[-1][1])
    async def test_reload_and_cancel(self):
        old=self.p.task
        self.p.config.plugin.refresh_interval_minutes=5
        await self.p.on_config_update('self',{},'1')
        self.assertTrue(old.done())
        self.assertEqual(self.p.service.refresh_interval,3600)
        current=self.p.task
        await self.p.on_unload()
        self.assertTrue(current.done())

    async def test_packaged_config_matches_model(self):
        config_path = Path(self.module.__file__).with_name("config.example.toml")
        with config_path.open("rb") as f:
            raw = tomllib.load(f)
        self.assertEqual(raw, self.module.DPSConfig().model_dump())
        self.assertEqual(raw["plugin"]["config_version"], "2.0.0")
        self.assertIs(raw["plugin"]["enabled"], True)
        self.assertEqual(self.module.DPSConfig.model_validate(raw).plugin.refresh_interval_minutes, 180)

    async def test_queries_never_sync_even_when_due(self):
        self.p.service.last_check_at=self.p.service.next_sync_at=0
        async def forbidden(): raise AssertionError('query tried network')
        with patch.object(self.p.service,'ensure_data',side_effect=forbidden) as sync:
            await self.command('排名 普通')
            await self.command('统计')
            result=await self.p.search_mhydps_dps('搜索 火神 8金 前2')
            self.assertIn('DPS',result)
            sync.assert_not_called()
        self.p.config.plugin.admin_qq=['111']
        await self.p.handle_command({'stream_id':'g','user_id':'111','platform':'other'},'更新')
        self.assertIn('仅 QQ',self.sender.texts[-1][1])
