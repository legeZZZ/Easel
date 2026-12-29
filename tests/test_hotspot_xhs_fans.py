"""Isolated collector and workbench tests using generated accounts and local SQLite."""
import tempfile
import time
import unittest
from pathlib import Path
from secrets import token_hex
from uuid import uuid4

from fastapi.testclient import TestClient

from easel.trends.archive import HotspotArchive
from easel.trends.cloud import CloudSettings, create_app
from easel.trends.desk import EditorialDesk
from easel.trends.note_ingest import EXTENSION_ORIGIN, sync_time
from easel.trends.xhs_fans import UPLOAD_PATH

SOURCE = 'a' * 24


class FansTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / 'desk.sqlite3'
        self.desk = EditorialDesk(HotspotArchive(path))
        app = create_app(CloudSettings(path, token_hex(), token_hex(), team_owner_username='admin'), schedule=False)

        def client():
            c = TestClient(app, base_url='https://testserver')
            self.addCleanup(c.close)
            return c
        self.owner, self.other, self.anon = client(), client(), client()
        password = 'Local test password 2026!'
        def activate(c, name, role, actor=None):
            invite = self.desk.invite(name, name, role, actor)
            return c.post('/api/v1/desk/activate', json={'code': invite['code'], 'password': password}).raise_for_status().json()
        actor = activate(self.owner, 'admin', 'admin')
        activate(self.other, 'other', 'agent', actor)
        self.aid = self.owner.post('/api/v1/desk/publishing-accounts', json={
            'name':'测试发布号', 'platform':'xiaohongshu', 'positioning':'测试粉丝同步',
            'profile_url':'https://www.xiaohongshu.com/user/profile/' + SOURCE,
        }).raise_for_status().json()['id']
        self.url = f'/api/v1/desk/publishing-accounts/{self.aid}/fans'
        self.now = time.time()

    def payload(self, **kwargs):
        return dict({'batch_id':str(uuid4()), 'schema_version':'1.0', 'source':'creator_fans_data',
                     'platform':'xiaohongshu', 'account_id':SOURCE, 'captured_at':sync_time(self.now),
                     'period_days':7, 'followers_count':53, 'gained':7, 'lost':1,
                     'gender':{'男性':42,'女性':58}, 'sources':{'首页推荐':62.9}, 'interests':['美食','健康']}, **kwargs)

    def send(self, payload, client=None, origin=EXTENSION_ORIGIN, key=None):
        return (client or self.owner).post(UPLOAD_PATH, json=payload,
            headers={'Origin':origin, 'Idempotency-Key': key or payload['batch_id']})

    def test_collection_and_periods(self):
        b = self.payload()
        self.assertEqual(self.owner.get(self.url).json()['items'], [])
        result = self.send(b)
        self.assertEqual(result.status_code, 201, result.text)
        self.assertEqual(result.json()['batch_id'], b['batch_id'])
        self.assertEqual(result.json()['followers_count'], 53)
        self.assertEqual(self.send(b).status_code, 200)
        self.assertEqual(self.send({**b,'lost':3}).status_code, 409)
        self.send(self.payload(period_days=30, gained=0, lost=2, followers_count=52,
                               captured_at=sync_time(self.now+1))).raise_for_status()
        data = self.owner.get(self.url).raise_for_status().json()
        self.assertEqual(data['followers_count'], 52)
        self.assertEqual([(r['period_days'],r['net']) for r in data['items']], [(30,-2),(7,6)])
        self.assertEqual(data['items'][1]['sources'], b['sources'])
        self.assertNotIn(SOURCE, str(data))
        with self.desk.archive.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM desk_xhs_fan_snapshots').fetchone()[0], 2)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM desk_xhs_batches').fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT source_account_id FROM desk_xhs_bindings').fetchone()[0], SOURCE)
        board = self.owner.get('/api/v1/desk/matrix-dashboard').raise_for_status().json()
        self.assertEqual(board['by_account'][0]['followers_count'], 52)

    def test_latest_per_day_and_no_rollback(self):
        self.send(self.payload(followers_count=0, captured_at=sync_time(self.now+2))).raise_for_status()
        self.assertFalse(self.send(self.payload(followers_count=200)).json()['current'])
        data = self.owner.get(self.url).json()
        self.assertEqual(data['followers_count'], 0)
        self.assertEqual(data['items'][0]['followers_count'], 0)
        with self.desk.archive.connect() as db:
            self.assertEqual(db.execute('SELECT followers_count FROM desk_account_follower_logs ORDER BY observed_day DESC').fetchone()[0], 0)

    def test_same_day_rollups_and_manual_edits(self):
        b = self.payload()
        self.send(b).raise_for_status()
        day = self.owner.get(self.url).json()['items'][0]['observed_day']
        self.owner.patch(f'/api/v1/desk/matrix-dashboard/accounts/{self.aid}/meta',
                         json={'followers_count':90, 'observed_day':day}).raise_for_status()
        later = self.payload(period_days=30, followers_count=54, captured_at=b['captured_at'])
        self.assertFalse(self.send(later).json()['current'])
        self.assertEqual(self.owner.get(self.url).json()['followers_count'],90)
        with self.desk.archive.connect() as db:
            logs = db.execute('SELECT followers_count FROM desk_account_follower_logs').fetchall()
            self.assertEqual([r[0] for r in logs],[90])

    def test_auth_binding_and_no_cross_account_history(self):
        b = self.payload()
        self.assertEqual(self.send(b, self.anon).status_code, 401)
        self.assertEqual(self.send(b, origin='https://testserver').status_code, 403)
        self.assertEqual(self.send(self.payload(account_id='b'*24)).status_code, 409)
        self.send(b).raise_for_status()
        self.assertEqual(self.send(b, self.other).status_code, 403)
        self.assertEqual(self.other.get(self.url).status_code, 404)
        self.assertEqual(self.anon.get(self.url).status_code, 401)

    def test_reject_invalid_counts_unexpected_data_and_bad_keys(self):
        for fields in [{'lost':-1},{'gained':False},{'followers_count':'1.2万'}, {'period_days':14},
                       {'sources':{'搜索':101}}, {'interests':['<script>']}, {'users':['private']},
                       {'captured_at':sync_time(self.now+3600)}]:
            self.assertEqual(self.send(self.payload(**fields)).status_code, 422, fields)
        self.assertEqual(self.send(self.payload(), key='invalid').status_code, 422)
        self.assertEqual(self.send(self.payload(extra='x'*18000)).status_code, 413)
        self.assertEqual(self.owner.get(self.url).json()['items'], [])
