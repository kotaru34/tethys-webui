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
        for flag in ('--mtp-unknown','--gdn-unknown','--draft-unknown','--lm-head-draft-unknown','--config'):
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

    def test_config_overlay_cli_precedence_and_no_mutation(self):
        config={'spec':'none','draft-tokens':3,'mtp-joint-acceptance':True,
                'mtp-staged-drafts':True,'mtp-constrained':False,
                'mtp-draft-vocab':'auto','gdn-async-commit':True,
                'context-store':'/old','context-store-max-gib':24,
                'ngram-volume':'/original.ngram','ngram-ram-mib':'auto',
                'allowed-host':['127.0.0.1','localhost'],'prefill-chunk':1024}
        old=dict(config)
        args=BASE+['--config','/some/profile.json']
        target,original,trial,new,effective=m['plan_with_config'](args,config,Path('/run/trial.json'))
        self.assertEqual(config,old)
        self.assertEqual(original,Path('/home/kotaru/inference/context-store'))
        self.assertEqual(new['context-store'],str(trial))
        self.assertEqual(new['spec'],'none')
        self.assertEqual(new['allowed-host'],config['allowed-host'])
        self.assertEqual(new['ngram-volume'],config['ngram-volume'])
        self.assertNotIn('gdn-async-commit',new)
        self.assertNotIn('draft-tokens',new)
        self.assertEqual(m['val'](effective,'--prefill-chunk',True),'4096')
        self.assertEqual(m['val'](target,'--config'),'/run/trial.json')
        self.assertEqual(m['val'](target,'--spec'),'none')

    def test_config_only_settings(self):
        argv=['/bin/ninfer-serve','/model.ninfer','--config','/some/profile.json']
        cfg={'spec':'mtp','draft-tokens':7,'mtp-draft-vocab':'off','mtp-constrained':True,
             'mtp-joint-acceptance':True,'mtp-staged-drafts':True,'gdn-async-commit':True,
             'max-concurrency':2,'prefill-chunk':4096,'prefill-cpu-share':0,
             'context-store':'/store','context-nvme-mib':65536,'context-store-max-gib':24}
        target,orig,trial,new,effective=m['plan_with_config'](argv,cfg,Path('/run/trial.json'))
        self.assertEqual(m['val'](target,'--spec'),'none')
        self.assertEqual(new['context-store'],'/store.tethys-mtp-ab')
        self.assertEqual(m['val'](effective,'--context-nvme-mib',True),'65536')
        self.assertEqual(new['context-nvme-mib'],65536)

    def test_config_rejects_unreviewed_active_speculation(self):
        with self.assertRaises(RuntimeError):
            m['plan_with_config'](BASE+['--config','/config'],{'mtp-unknown':True},Path('/run/trial.json'))

    def test_all_reviewed_option_classes(self):
        # Exercise every recognized option at once (a parser fixture, not a valid
        # production combination of distinct speculative backends).
        extra=[]
        for flag in sorted(m['VALUE_FLAGS']-{'--draft-tokens','--mtp-draft-vocab'}):
            extra.extend((flag,'1'))
        extra.extend(sorted(m['SWITCH_FLAGS']-m['REQUIRED_SWITCH_FLAGS']-{'--no-mtp-constrained'}))
        extra.extend(['--relaxed-drafting','0.75'])
        keep=['--gdn-head-map','--gdn-state-fp16','--ngram-flag-wait','--ngram-keepalive-ms','100']
        target,*_=m['plan'](BASE+extra+keep)
        expected,*_=m['plan'](BASE)
        self.assertEqual(target,expected+keep)

    def test_config_preserves_core_options_and_removes_all_speculation(self):
        cfg={flag[2:]:True for flag in m['SWITCH_FLAGS']-{'--no-mtp-constrained'}}
        cfg.update({flag[2:]:1 for flag in m['VALUE_FLAGS']})
        cfg.update({'relaxed-drafting':0.5,'no-mtp-constrained':True,
                    'gdn-head-map':True,'gdn-state-fp16':True,
                    'ngram-flag-wait':True,'ngram-keepalive-ms':100})
        target,_,_,new,_=m['plan_with_config'](BASE+['--config','/config'],cfg,Path('/run/trial.json'))
        self.assertEqual(new,{'gdn-head-map':True,'gdn-state-fp16':True,
                              'ngram-flag-wait':True,'ngram-keepalive-ms':100})
        self.assertFalse(set(target)&m['REMOVE_FLAGS'])

    def test_optional_probability(self):
        expected,*_=m['plan'](BASE)
        for suffix in (['--relaxed-drafting'],['--relaxed-drafting','.25'],['--relaxed-drafting','1e-1']):
            self.assertEqual(m['plan'](BASE+suffix+['--gdn-head-map'])[0],expected+['--gdn-head-map'])
        for suffix in (['--relaxed-drafting','4'],['--draft-model','--gdn-head-map']):
            with self.assertRaises(RuntimeError):
                m['plan'](BASE+suffix)

    def test_unknown_diagnostic_names_only_and_speed_guard(self):
        with self.assertRaisesRegex(RuntimeError,'--mtp-surprise') as caught:
            m['plan'](BASE+['--mtp-surprise=SECRET'])
        self.assertNotIn('SECRET',str(caught.exception))
        with self.assertRaisesRegex(RuntimeError,'reenable'):
            m['plan'](BASE+['--speed','fast'])

    def test_remote_checkpoint_store_refused(self):
        with self.assertRaisesRegex(RuntimeError,'Remote checkpoint'):
            m['plan'](BASE+['--context-store-peer','https://example.invalid'])

    def test_idle_only(self):
        self.assertTrue(m['idle']({'requests':{'running':0,'admitted':0}}))
        self.assertFalse(m['idle']({'requests':{'running':0,'materializing':1}}))


if __name__=='__main__':
    unittest.main()
