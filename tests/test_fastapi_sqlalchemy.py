"""End-to-end tests for the production FastAPI + SQLAlchemy runtime."""
import os, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_TMP = tempfile.mkdtemp(prefix='relay-fastapi-tests-')
os.environ['DATABASE_URL'] = f"sqlite:///{_TMP}/relay_test.db"
os.environ['JWT_SECRET'] = 'test-secret-0123456789abcdef0123456789abcdef'
os.environ['BOOTSTRAP_ADMIN_KEY'] = 'test-bootstrap-secret'
os.environ['ENVIRONMENT'] = 'test'

from alembic.config import Config
from alembic import command
cfg = Config(str(ROOT / 'alembic.ini'))
cfg.set_main_option('script_location', str(ROOT / 'migrations'))
command.upgrade(cfg, 'head')

from fastapi.testclient import TestClient
from app.main import app
from app.core.config import settings as api_settings
api_settings.bootstrap_admin_key = 'test-bootstrap-secret'
api_settings.jwt_secret = os.environ['JWT_SECRET']
from relay.sqlalchemy_db import Database
from relay import store, queue
from relay.engine.worker import build_worker

class FastAPISQLAlchemyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)
        response = cls.client.post('/api/v1/auth/bootstrap', headers={'X-Setup-Key': 'test-bootstrap-secret'},
                                   json={'email': 'root@example.com', 'password': 'test-password-12345'})
        if response.status_code not in (200, 409):
            raise AssertionError(response.text)
        if response.status_code == 200:
            cls.token = response.json()['access_token']
        else:
            login = cls.client.post('/api/v1/auth/token', data={'username':'root@example.com','password':'test-password-12345'})
            cls.token = login.json()['access_token']
        cls.headers = {'Authorization': f'Bearer {cls.token}'}

    @classmethod
    def tearDownClass(cls):
        cls.client.close()
        from app.core.database import engine
        engine.dispose()

    def test_workflow_run_worker_and_idempotency(self):
        definition = {'start':'pause','nodes':[{'id':'pause','type':'delay','params':{'seconds':0}}]}
        created = self.client.post('/api/v1/workflows', headers=self.headers,
            json={'name':'worker-e2e','description':'integration','definition':definition})
        self.assertEqual(created.status_code, 201, created.text)
        workflow_id = created.json()['id']
        published = self.client.post(f'/api/v1/workflows/{workflow_id}/publish', headers=self.headers)
        self.assertEqual(published.status_code, 200, published.text)
        headers = {**self.headers, 'Idempotency-Key':'same-request-001'}
        started = self.client.post(f'/api/v1/workflows/{workflow_id}/runs', headers=headers, json={'hello':'relay'})
        self.assertEqual(started.status_code, 202, started.text)
        run_id = started.json()['id']
        self.assertTrue(build_worker().run_once())
        detail = self.client.get(f'/api/v1/runs/{run_id}', headers=self.headers)
        self.assertEqual(detail.status_code, 200, detail.text)
        self.assertEqual(detail.json()['status'], 'succeeded')
        duplicate = self.client.post(f'/api/v1/workflows/{workflow_id}/runs', headers=headers, json={'hello':'relay'})
        self.assertEqual(duplicate.status_code, 202)
        self.assertTrue(duplicate.json()['deduplicated'])
        self.assertEqual(duplicate.json()['id'], run_id)

    def test_console_is_served_by_fastapi(self):
        response = self.client.get('/console')
        self.assertEqual(response.status_code, 200)
        self.assertIn('Relay Console', response.text)

    def test_role_boundary_viewer_cannot_create_workflow(self):
        user = self.client.post('/api/v1/users', headers=self.headers,
            json={'email':'viewer@example.com','password':'viewer-password-123','role':'viewer'})
        self.assertEqual(user.status_code, 201, user.text)
        login = self.client.post('/api/v1/auth/token', data={'username':'viewer@example.com','password':'viewer-password-123'})
        viewer_headers = {'Authorization': 'Bearer ' + login.json()['access_token']}
        result = self.client.post('/api/v1/workflows', headers=viewer_headers,
            json={'name':'not-allowed','definition':{'start':'x','nodes':[{'id':'x','type':'delay','params':{'seconds':0}}]}})
        self.assertEqual(result.status_code, 403)


    def test_worker_crash_after_external_effect_recovers_without_duplicate(self):
        import time
        from tests import support
        from relay.engine.executor import FaultInjector
        from relay.errors import SimulatedCrash
        env = support.Env()
        try:
            os.environ['RELAY_WORLD_URL'] = env.settings.world_url
            os.environ['RELAY_LEASE_SECONDS'] = '0.2'
            definition = {'start':'send','nodes':[{'id':'send','type':'notify','params':{
                'channel':'email','to':'customer@example.com','subject':'Hello','message':'durable'}}]}
            created = self.client.post('/api/v1/workflows', headers=self.headers,
                json={'name':'crash-recovery','definition':definition})
            self.assertEqual(created.status_code, 201, created.text)
            workflow_id = created.json()['id']
            self.assertEqual(self.client.post(f'/api/v1/workflows/{workflow_id}/publish', headers=self.headers).status_code, 200)
            started = self.client.post(f'/api/v1/workflows/{workflow_id}/runs', headers=self.headers, json={})
            run_id = started.json()['id']
            crashing_worker = build_worker(faults=FaultInjector('after_effect:send', kill=lambda: (_ for _ in ()).throw(SimulatedCrash())))
            with self.assertRaises(SimulatedCrash):
                crashing_worker.run_once()
            self.assertEqual(len(env.executed('/email/send')), 1)
            time.sleep(0.3)  # let the durable lease expire
            recovery_worker = build_worker()
            self.assertTrue(recovery_worker.run_once())
            final = self.client.get(f'/api/v1/runs/{run_id}', headers=self.headers).json()
            self.assertEqual(final['status'], 'succeeded')
            self.assertEqual(len(env.executed('/email/send')), 1, 'Idempotency-Key prevents duplicate external effect')
        finally:
            os.environ.pop('RELAY_WORLD_URL', None)
            os.environ.pop('RELAY_LEASE_SECONDS', None)
            env.close()



    def test_webhook_secret_and_cancel_routes(self):
        definition = {'start':'pause','nodes':[{'id':'pause','type':'delay','params':{'seconds':30}}]}
        created = self.client.post('/api/v1/workflows', headers=self.headers,
            json={'name':'webhook-flow','definition':definition})
        self.assertEqual(created.status_code, 201, created.text)
        workflow_id = created.json()['id']
        self.client.post(f'/api/v1/workflows/{workflow_id}/publish', headers=self.headers)
        rotated = self.client.post(f'/api/v1/workflows/{workflow_id}/webhook-secret/rotate', headers=self.headers)
        self.assertEqual(rotated.status_code, 200, rotated.text)
        secret = rotated.json()['webhook_secret']
        bad = self.client.post(f'/api/v1/hooks/{workflow_id}', headers={'X-Relay-Secret':'wrong'}, json={'event':'test'})
        self.assertEqual(bad.status_code, 401)
        hook_headers = {'X-Relay-Secret':secret, 'Idempotency-Key':'webhook-event-1'}
        accepted = self.client.post(f'/api/v1/hooks/{workflow_id}', headers=hook_headers, json={'event':'test'})
        self.assertEqual(accepted.status_code, 202, accepted.text)
        run_id = accepted.json()['run_id']
        repeated = self.client.post(f'/api/v1/hooks/{workflow_id}', headers=hook_headers, json={'event':'test'})
        self.assertTrue(repeated.json()['deduplicated'])
        cancelled = self.client.post(f'/api/v1/runs/{run_id}/cancel', headers=self.headers)
        self.assertEqual(cancelled.status_code, 200, cancelled.text)
        self.assertEqual(cancelled.json()['status'], 'cancelled')

    def test_sqlalchemy_sqlite_backup_restore_and_retention(self):
        import sqlite3
        from app.maintenance import backup_database, restore_database, prune_terminal_runs
        from app.core.config import settings as cfg
        from pathlib import Path
        backup_path = Path(_TMP) / 'relay-backup.db'
        restored_path = Path(_TMP) / 'relay-restored.db'
        backup_database(str(backup_path))
        restore_database(str(backup_path), f'sqlite:///{restored_path}')
        with sqlite3.connect(restored_path) as conn:
            self.assertEqual(conn.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
            names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertIn('engine_runs', names)
            self.assertIn('api_workflows', names)
        db = Database()
        snapshot = {'start':'end','nodes':{'end':{'id':'end','type':'delay','params':{'seconds':0}}},'limits':{'max_steps':2}}
        with db.tx() as conn:
            store.insert_workflow(conn, id='retention-test-wf', name='retention-test', description='', definition=snapshot, webhook_secret='secret')
            run = store.insert_run(conn, workflow_id='retention-test-wf', trigger_type='manual', trigger={}, snapshot=snapshot, idempotency_key=None)
            conn.execute("UPDATE runs SET status='succeeded', finished_at=? WHERE id=?", ('2000-01-01T00:00:00.000Z', run['id']))
        self.assertEqual(prune_terminal_runs(1), 1)
        self.assertIsNone(store.get_run(db.conn(), run['id']))

    def test_approval_is_one_time_and_step_bound(self):
        db = Database()
        snap = {'start':'a','nodes':{'a':{'id':'a','type':'approval','params':{'title':'Approve'}},
                                    'b':{'id':'b','type':'order_action','params':{'action':'refund','order_id':'ord-1'}}},
                'limits':{'max_steps':10}}
        with db.tx() as conn:
            store.insert_workflow(conn, id='approval-test-wf', name='approval-test', description='',
                                  definition=snap, webhook_secret='secret')
            run = store.insert_run(conn, workflow_id='approval-test-wf', trigger_type='manual',
                                   trigger={}, snapshot=snap, idempotency_key=None)
            first = store.insert_step(conn, run_id=run['id'], seq=1, node_id='a', node_type='approval', idempotency_key='step-1')
            second = store.insert_step(conn, run_id=run['id'], seq=2, node_id='b', node_type='order_action', idempotency_key='step-2')
            approval = store.insert_approval(conn, run_id=run['id'], step_id=first['id'], node_id='a',
                                             title='Approve', context={}, action_fingerprint='a'*64)
            conn.execute("UPDATE approvals SET status='approved' WHERE id=?", (approval['id'],))
            self.assertTrue(store.has_approved_before(conn, run['id'], 2, 'a'*64))
            self.assertTrue(store.has_approved_before(conn, run['id'], 2, 'a'*64), 'same step can resume after crash')
            third = store.insert_step(conn, run_id=run['id'], seq=3, node_id='b', node_type='order_action', idempotency_key='step-3')
            self.assertFalse(store.has_approved_before(conn, run['id'], 3, 'a'*64), 'approval cannot authorize a later loop iteration')

if __name__ == '__main__': unittest.main()
