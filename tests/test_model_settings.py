import unittest
import os
import sqlite3
from unittest.mock import patch

import test_harness as support
from agent_platform.contracts import PlatformError
from agent_platform.models import DeepSeekAdapter
from agent_platform.gateway import CommandGateway


class ModelSettingsTest(unittest.TestCase):
    setUp = support.HarnessTest.setUp
    tearDown = support.HarnessTest.tearDown
    task = support.HarnessTest.task

    def settings(self):
        from agent_platform.settings import ModelSettings
        return ModelSettings(self.store)

    def test_versioned_settings_store_references_and_reject_secret_fields(self):
        service = self.settings()
        self.assertFalse(service.current(self.project)['configured'])
        saved = service.configure(self.project, 'deepseek-chat', 'a' * 32, 0, 'settings-once')
        self.assertEqual(service.configure(self.project, 'deepseek-chat', 'a' * 32, 0, 'settings-once'), saved)
        self.assertEqual(saved['version'], 1)
        newer = service.configure(self.project, 'deepseek-reasoner', 'b' * 32, 1, 'settings-next')
        self.assertEqual(newer['version'], 2)
        self.assertEqual(service.get(self.project, 1)['model'], 'deepseek-chat')
        with self.assertRaises(PlatformError):
            service.configure(self.project, 'stale', 'c' * 32, 1, 'settings-stale')
        with self.assertRaises(PlatformError):
            service.configure(self.project, 'model', '../secret', 2, 'bad-reference')

    def test_run_pins_configuration_and_start_request_is_idempotent(self):
        service = self.settings()
        config = service.configure(self.project, 'deepseek-chat', 'a' * 32, 0, 'configure')
        run = self.harness.start(self.task(), 'deepseek', model_config=service.snapshot(self.project), request_id='start-once')
        service.configure(self.project, 'another-model', 'b' * 32, 1, 'reconfigure')
        again = self.harness.start(self.task(), 'deepseek', model_config={key: config[key] for key in ('project_id','version','provider','model','credential_ref')}, request_id='start-once')
        self.assertEqual(run, again)
        self.assertEqual(self.harness.model_config(run)['version'], 1)
        self.assertEqual(self.harness.model_config(run)['model'], 'deepseek-chat')
        with self.assertRaises(PlatformError):
            self.harness.start(self.task(), 'deepseek', model_config=service.snapshot(self.project), request_id='start-once')

    def test_explicit_adapter_key_does_not_use_or_change_environment(self):
        with patch.dict(os.environ, {'DEEPSEEK_API_KEY': 'parent-key', 'DEEPSEEK_MODEL': 'parent-model'}):
            adapter = DeepSeekAdapter(model='test-model', api_key='worker-only-key')
            self.assertEqual(adapter.key, 'worker-only-key')
            self.assertEqual(os.environ['DEEPSEEK_API_KEY'], 'parent-key')
            with self.assertRaises(PlatformError):
                DeepSeekAdapter(model='test-model', api_key='')

    def test_configured_run_overrides_new_adapter_model_before_request(self):
        self.settings().configure(self.project, 'saved-model', 'a' * 32, 0, 'saved')
        run = self.harness.start(self.task(), 'deepseek', model_config=self.settings().snapshot(self.project))
        class ObserveModel:
            model = 'wrong-model'
            def complete(adapter, messages, tools):
                self.assertEqual(adapter.model, 'saved-model')
                raise PlatformError('OBSERVED', 'stop before request')
        with self.assertRaises(PlatformError) as error:
            self.harness.execute(run, ObserveModel())
        self.assertEqual(error.exception.code, 'OBSERVED')
        self.assertEqual(self.store.get('runs', run)['state'], 'paused')

    def test_gateway_rejects_raw_keys_and_cross_project_access(self):
        gateway = CommandGateway(self.store, allowed_projects={self.project})
        params = {'project_id': self.project, 'model': 'model', 'credential_ref': 'a' * 32,
                  'expected_version': 0, 'request_id': 'gateway-config'}
        for invalid in ({**params, 'api_key': 'never-store-this-key'}, {**params, 'project_id': 'other'}):
            with self.assertRaises(PlatformError):
                gateway.dispatch('models.configure', invalid)
        gateway.dispatch('models.configure', params)
        for query in ('UPDATE model_configs SET model=\'forged\'', 'DELETE FROM model_configs'):
            with self.assertRaises(sqlite3.IntegrityError):
                self.store.db.execute(query)
        self.assertNotIn('never-store-this-key', '\n'.join(self.store.db.iterdump()))
        config = self.settings().snapshot(self.project)
        with self.assertRaises(PlatformError):
            self.harness.start(self.task(), 'deepseek', model_config={**config, 'api_key': 'secret'})

    def test_legacy_runs_keep_explicit_cli_configuration(self):
        run = self.harness.start(self.task(), 'fake')
        self.assertIsNone(self.harness.model_config(run))

    def test_snapshot_restore_preserves_pinned_model_reference_without_credentials(self):
        from agent_platform.settings import ModelSettings
        from agent_platform.snapshots import SnapshotService
        from agent_platform.storage import Store
        from agent_platform.runtime import Harness
        self.settings().configure(self.project, 'original-model', 'a' * 32, 0, 'original')
        run = self.harness.start(self.task(), 'deepseek', model_config=self.settings().snapshot(self.project))
        self.settings().configure(self.project, 'new-model', 'b' * 32, 1, 'newer')
        snapshot = self.root / 'snapshot'
        SnapshotService(self.store).create(snapshot)
        target = self.root / 'restored'
        SnapshotService.restore(snapshot, target)
        restored = Store(target)
        try:
            self.assertEqual(Harness(restored).model_config(run)['model'], 'original-model')
            self.assertEqual(ModelSettings(restored).current(self.project)['model'], 'new-model')
            self.assertFalse((target / 'credentials').exists())
        finally:
            restored.close()
