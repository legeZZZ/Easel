"""Synthetic homepage snapshots, no live requests."""
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from secrets import token_hex
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from easel.trends.archive import HotspotArchive
from easel.trends.cloud import CloudSettings, create_app
from easel.trends.desk import EditorialDesk
from easel.trends.channels_followers import UPLOAD_PATH
from easel.trends.follower_snapshots import SHANGHAI
from easel.trends.note_ingest import EXTENSION_ORIGIN

FINDER = 'v2_demo@finder'


class ChannelsFollowersTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / 'test.sqlite3'
        self.desk = EditorialDesk(HotspotArchive(path))
        app = create_app(CloudSettings(path, token_hex(), token_hex(), team_owner_username='admin'), schedule=False)

        def client():
            c = TestClient(app, base_url='https://testserver')
            self.addCleanup(c.close)
            return c
        self.owner, self.other, self.anon = client(), client(), client()
        def activate(c, name, role, actor=None):
            invite = self.desk.invite(name, name, role, actor)
            return c.post('/api/v1/desk/activate', json={'code':invite['code'], 'password':'Local test password 2026!'}).raise_for_status().json()
        actor = activate(self.owner, 'admin', 'admin')
        activate(self.other, 'other', 'agent', actor)
        self.aid = self.owner.post('/api/v1/desk/publishing-accounts', json={
            'platform':'wechat_channels','platform_account':FINDER,'name':'示例视频号','positioning':'本地测试',
        }).raise_for_status().json()['id']
        self.url = f'/api/v1/desk/publishing-accounts/{self.aid}/channels-followers'
        self.now = datetime.now(SHANGHAI)

    def payload(self, total=108, **kwargs):
        return dict({'schema_version':'1.0','batch_id':str(uuid4()),'platform':'wechat_channels',
                     'source':'channels_home','account_id':FINDER,'captured_at':self.now.isoformat(),
                     'followers_count':total}, **kwargs)

    def send(self, data, client=None, origin=EXTENSION_ORIGIN, key=None):
        return (client or self.owner).post(UPLOAD_PATH,json=data,
            headers={'Origin':origin, 'Idempotency-Key':key or data['batch_id']})

    def test_daily_latest_and_replay(self):
        start = self.now.replace(hour=11,minute=0,second=0,microsecond=0)
        from easel.trends import channels_followers
        for offset,total in [(-2,120),(-1,100),(0,104)]:
            at = start + timedelta(days=offset)
            with patch.object(channels_followers, 'time') as clock:
                clock.time.return_value = at.timestamp() + 1
                b = self.payload(total,captured_at=at.isoformat())
                r = self.send(b)
                self.assertEqual(r.status_code,201,r.text)
                self.assertEqual(r.json()['followers_count'],total)
                self.assertTrue(self.send(b).json()['duplicate'])
                self.assertEqual(self.send({**b,'followers_count':999}).status_code,409)
        with patch.object(channels_followers, 'time') as clock:
            clock.time.return_value = start.timestamp()+5
            self.assertFalse(self.send(self.payload(33,captured_at=(start-timedelta(minutes=1)).isoformat())).json()['current'])
        data = self.owner.get(self.url).raise_for_status().json()
        self.assertEqual([r['followers_count'] for r in data['items']],[104,100,120])
        self.assertEqual([r['change'] for r in data['items']],[4,-20,None])
        self.assertNotIn(FINDER,str(data))
        board = self.owner.get('/api/v1/desk/matrix-dashboard?time_range=7d').raise_for_status().json()
        account = board['by_account'][0]
        self.assertEqual(account['followers_count'],104)
        self.assertEqual(account['follower_snapshot_delta'],-16)
        self.assertEqual(board['macro']['net_fans'],-16)
        report = self.owner.get('/api/v1/desk/matrix-dashboard/export?time_range=7d').raise_for_status().json()
        self.assertIn('净增粉：-16', report['briefing_text'])
        self.assertNotIn('+-', report['briefing_text'])
        platform = next(p for p in board['by_platform'] if p['platform']=='wechat_channels')
        self.assertEqual(platform['followers_count'],104)
        self.assertEqual(platform['followers_known_accounts'],1)
        self.assertEqual(platform['followers_compared_accounts'],1)
        self.assertEqual(account['total_posts'],0)
        with self.desk.archive.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM desk_account_follower_logs').fetchone()[0],3)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM desk_channels_batches').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM desk_channels_follower_snapshots').fetchone()[0],4)

    def test_zero_auth_and_binding(self):
        b=self.payload(0)
        self.assertEqual(self.send(b,self.anon).status_code,401)
        self.assertEqual(self.send(b,origin='https://testserver').status_code,403)
        self.assertEqual(self.send(self.payload(account_id='other@finder')).status_code,409)
        self.assertEqual(self.send(b).status_code,201)
        self.assertEqual(self.send(b,self.other).status_code,403)
        self.assertEqual(self.other.get(self.url).status_code,404)
        self.assertEqual(self.anon.get(self.url).status_code,401)
        row=self.owner.get(self.url).json()['items'][0]
        self.assertEqual(row['followers_count'],0)
        self.assertIsNone(row['change'])

    def test_reject_unverified_counts_and_extra_fields(self):
        for value in [-1,True,'1.6万',1.5,10000000001,None]:
            self.assertEqual(self.send(self.payload(value)).status_code,422)
        self.assertEqual(self.send(self.payload(personal_list=['private'])).status_code,422)
        self.assertEqual(self.send(self.payload(),key='wrong').status_code,422)
        self.assertEqual(self.send(self.payload(captured_at=(self.now+timedelta(hours=3)).isoformat())).status_code,422)
        self.assertEqual(self.owner.get(self.url).json()['items'],[])

    def test_reconciling_an_older_mcn_report_preserves_homepage_total(self):
        from easel.trends.wechat_mcn_ingest import reconcile_wechat_mcn_matches
        self.send(self.payload(104)).raise_for_status()
        day = self.now.date().isoformat()
        old = (self.now - timedelta(seconds=10)).isoformat()
        with self.desk.write() as db:
            db.execute('''
                INSERT INTO desk_wechat_mcn_batches
                (batch_id,payload_hash,accepted_count,captured_at,received_at,source,range_type,
                 period_label,start_date,end_date,is_full_roster,search_filter_empty)
                VALUES ('mcn','test',1,?,?,'csv','7d','demo',?,?,1,1)
            ''', (old, self.now.timestamp(), day, day))
            db.execute('''
                INSERT INTO desk_wechat_mcn_authors
                (author_id,author_name,latest_batch_id,period_end_date,captured_at,followers_count,updated_at)
                VALUES ('sphExample','示例视频号','mcn',?,?,65,?)
            ''', (day,old,self.now.timestamp()))
            reconcile_wechat_mcn_matches(db)
            self.assertEqual(db.execute('SELECT matched_account_id FROM desk_wechat_mcn_authors').fetchone()[0],self.aid)
            self.assertEqual(db.execute('SELECT followers_count FROM desk_publishing_accounts').fetchone()[0],104)
            self.assertEqual(db.execute('SELECT followers_count FROM desk_account_follower_logs').fetchone()[0],104)
            db.execute('UPDATE desk_wechat_mcn_authors SET captured_at=?', ((self.now + timedelta(seconds=2)).isoformat(),))
            reconcile_wechat_mcn_matches(db)
            self.assertEqual(db.execute('SELECT followers_count FROM desk_publishing_accounts').fetchone()[0],65)
