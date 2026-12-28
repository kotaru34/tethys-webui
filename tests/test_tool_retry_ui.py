import os
import hashlib
import io
import json
import runpy
import tarfile
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch as mock_patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import patch_tool_retry_ui as ui
import patch_tool_retry_reasoning as retry


class PatchTests(unittest.TestCase):
    def test_patch_anchors(self):
        source = "router = APIRouter()\nget_admin_user\nHTTPException\nDepends\n"
        self.assertEqual(ui.patch_api(ui.patch_api(source)), ui.patch_api(source))
        with self.assertRaises(ValueError):
            ui.patch_api('missing')
        features = "\timport AdminSettingSection from './AdminSettingSection.svelte';\n\t\t\t<AdminSettingSection title={$i18n.t('Skills')}>\n"
        self.assertEqual(ui.patch_features(ui.patch_features(features)), ui.patch_features(features))
        with self.assertRaises(ValueError):
            ui.patch_features('missing')


class ArtifactTests(unittest.TestCase):
    def test_artifact_checks(self):
        installer = runpy.run_path(str(ui.ROOT / 'ops/hotfix-tool-retry-ui.py'))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            artifact = root / 'artifact'
            artifact.mkdir()
            archive = artifact / 'frontend.tar.gz'
            def make(entries):
                with tarfile.open(archive, 'w:gz') as tar:
                    for name, value in entries:
                        member = tarfile.TarInfo(name)
                        member.size = len(value)
                        tar.addfile(member, io.BytesIO(value))
                (artifact/'manifest.json').write_text(json.dumps({
                    'revision':'fixture', 'upstream':installer['UPSTREAM'],
                    'sha256':hashlib.sha256(archive.read_bytes()).hexdigest()}))
            valid = [('build/index.html',b'index'),('build/_app/ui.js',b'Save retry settings')]
            make(valid)
            destination = root/'valid'
            destination.mkdir()
            self.assertTrue(installer['unpack'](artifact,destination,'fixture').is_dir())
            with self.assertRaises(ValueError):
                installer['unpack'](artifact,destination,'wrong-revision')
            archive.write_bytes(b'corrupted')
            with self.assertRaises(ValueError):
                installer['unpack'](artifact,destination,'fixture')
            make(valid + [('build/../../escape',b'bad')])
            destination = root/'bad'
            destination.mkdir()
            with self.assertRaises(ValueError):
                installer['unpack'](artifact,destination,'fixture')
            self.assertFalse((root/'escape').exists())


class ApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'tethys-tool-retry.json'
        config = {}
        exec(retry.CONFIG_SOURCE, config)
        self.validate = config['tethys_validate_retry_config']
        self.module = types.ModuleType('open_webui.routers.openai')
        self.module.tethys_retry_config_path = lambda: self.path
        self.module.tethys_validate_retry_config = self.validate
        self.module_patch = mock_patch.dict(sys.modules, {'open_webui.routers.openai': self.module})
        self.module_patch.start()
        self.admin = types.SimpleNamespace(role='admin')
        self.member = types.SimpleNamespace(role='user')
        class HTTPException(Exception):
            def __init__(self,status_code,detail):
                self.status_code, self.detail = status_code, detail
        class Router:
            def __init__(self):
                self.routes = {}
            def get(self,path):
                return self.register('GET',path)
            def post(self,path):
                return self.register('POST',path)
            def register(self,method,path):
                def decorator(fn):
                    self.routes[(method,path)] = fn
                    return fn
                return decorator
        self.router = Router()
        self.ns = {'router':self.router,'HTTPException':HTTPException,
                   'Depends':lambda fn:fn,'get_admin_user':lambda:None}
        self.http_error = HTTPException
        exec((ui.ROOT/'tool_retry_ui/admin_api.py').read_text(),self.ns)
        self.get = self.router.routes[('GET','/tethys/tool-retry')]
        self.post = self.router.routes[('POST','/tethys/tool-retry')]

    async def asyncTearDown(self):
        self.module_patch.stop()
        self.temp.cleanup()

    async def test_admin_only_and_persistence(self):
        with self.assertRaises(self.http_error) as err:
            await self.get(self.member)
        self.assertEqual(err.exception.status_code,403)
        with self.assertRaises(self.http_error) as err:
            await self.post({},self.member)
        self.assertEqual(err.exception.status_code,403)
        self.assertFalse(self.path.exists())
        state = await self.get(self.admin)
        self.assertEqual(state['config']['scope'],'admins')
        saved = await self.post({'config':{**state['config'],'scope':'all','force_after':4,'force_mode':'high'},'revision':state['revision']},self.admin)
        self.assertEqual((await self.get(self.admin)),saved)
        self.assertEqual(saved['config']['force_after'],4)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertNotEqual(saved['revision'],state['revision'])

    async def test_conflict_invalid_and_corrupt_file(self):
        first = await self.get(self.admin)
        await self.post({'config':{'scope':'off'},'revision':first['revision']},self.admin)
        before = self.path.read_bytes()
        with self.assertRaises(self.http_error) as err:
            await self.post({'config':{'scope':'all'},'revision':first['revision']},self.admin)
        self.assertEqual(err.exception.status_code,409)
        self.assertEqual(self.path.read_bytes(),before)
        with self.assertRaises(self.http_error) as err:
            await self.post({'config':{'force_after':0},'revision':first['revision']},self.admin)
        self.assertEqual(err.exception.status_code,400)
        self.path.write_text('{invalid')
        with self.assertRaises(self.http_error) as err:
            await self.get(self.admin)
        self.assertEqual(err.exception.status_code,503)

if __name__ == '__main__':
    unittest.main()
