import runpy
import unittest
from pathlib import Path

m=runpy.run_path(str(Path(__file__).resolve().parents[1]/'ops/ninfer-mtp-ab.py'))

BASE=['/home/kotaru/inference/backends/ninfer-0.25.0-tethys/ninfer-serve',
      '/models/flash.ninfer','--max-concurrency','2','--max-context','524288',
      '--spec','mtp','--draft-tokens','7','--mtp-joint-acceptance',
      '--mtp-staged-drafts','--mtp-constrained','--mtp-draft-vocab','off',
      '--gdn-async-commit','--prefill-cpu-share','0','--prefill-chunk','4096',
      '--ngram-ram-mib','auto','--ngram-volume','/models/flash.ninfer.ngram',
      '--context-store','/home/kotaru/inference/context-store','--context-store-max-gib','24',
      '--context-nvme-mib','65536','--context-nvme-dir','/tmp/ninfer']


class MtpTrial(unittest.TestCase):
    def test_exact_delta(self):
        new,original,trial=m['plan'](BASE)
        expected=['/home/kotaru/inference/backends/ninfer-0.25.0-tethys/ninfer-serve',
                  '/models/flash.ninfer','--max-concurrency','2','--max-context','524288',
                  '--spec','none','--prefill-cpu-share','0','--prefill-chunk','4096',
                  '--ngram-ram-mib','auto','--ngram-volume','/models/flash.ninfer.ngram',
                  '--context-store','/home/kotaru/inference/context-store.tethys-mtp-ab',
                  '--context-store-max-gib','24','--context-nvme-mib','65536',
                  '--context-nvme-dir','/tmp/ninfer']
        self.assertEqual(new,expected)
        self.assertNotEqual(original,trial)
        self.assertEqual(BASE[6:10],['--spec','mtp','--draft-tokens','7'])

    def test_fail_closed_unknown_flags(self):
        for flag in ('--mtp-rows-verify','--gdn-unknown','--draft-model','--lm-head-draft','--config'):
            with self.subTest(flag=flag), self.assertRaises(RuntimeError):
                m['plan'](BASE+[flag])

    def test_fail_closed_missing_required_setting(self):
        with self.assertRaises(RuntimeError):
            m['plan']([x for x in BASE if x!='--gdn-async-commit'])

    def test_runtime_override_quoting(self):
        new,*_=m['plan'](BASE)
        data=m['render'](new).decode()
        self.assertIn('[Service]\nExecStart=\nExecStart=:',data)
        self.assertEqual(m['quote_systemd']('space a%$b"c'),'"space a%%$b\\"c"')
        with self.assertRaises(RuntimeError):
            m['quote_systemd']('bad\nline')
        direct='[Service]\nExecStart=:'+ ' '.join(m['quote_systemd'](s) for s in BASE)
        self.assertEqual(m['unit_args'](direct),BASE)

    def test_idle_only(self):
        self.assertTrue(m['idle']({'requests':{'running':0,'admitted':0}}))
        self.assertFalse(m['idle']({'requests':{'running':0,'materializing':1}}))


if __name__=='__main__':
    unittest.main()
