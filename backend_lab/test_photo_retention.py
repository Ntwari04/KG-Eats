"""Retention of courier photos: ID, licence and selfie uploads are personal data and must not pile up.

Two rules, both from config/retention.json (placeholders for the team to agree):
- the photos of a rejected applicant are removed `rejected_photos_days` after the rejection;
- an upload that no application points to is removed `unused_photos_days` after it was made.
Photos of pending, approved and suspended couriers are kept: they are the evidence for the decision. Removing a
photo never removes the application, the decision or its reason.

Needs Postgres (see pg_testdb.py); skipped without KE_TEST_DATABASE_URL.
"""
import io
import sys
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import pg_testdb

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

if pg_testdb.AVAILABLE:
    import sqlalchemy as sa
    from app import audit, documents, retention, sweep
    from app.payments.service import PaymentsConfig
    from app.retention import RetentionConfig

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
JPEG = b'\xff\xd8\xff\xe0' + b'0' * 40
CFG = RetentionConfig(180, 30, 7) if pg_testdb.AVAILABLE else None


def days(n):
    return timedelta(days=n)


@unittest.skipUnless(pg_testdb.AVAILABLE, pg_testdb.SKIP_REASON)
class PhotoRetentionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url, cls.drop = pg_testdb.create_migrated_database()
        cls.engine = sa.create_engine(cls.url, pool_size=5)
        audit.install(cls.engine)
        cls.n = 0
        with cls.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users (id, role, phone) VALUES ('boss','admin','+250788600090')"))

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()
        cls.drop()

    def setUp(self):
        with self.engine.begin() as c:
            c.execute(sa.text('DELETE FROM courier_documents'))
            c.execute(sa.text('DELETE FROM uploaded_files'))
            c.execute(sa.text("SET LOCAL session_replication_role = replica"))
            c.execute(sa.text('DELETE FROM courier_events'))
            c.execute(sa.text('DELETE FROM couriers'))

    # --- helpers ----------------------------------------------------------------------------------------
    def person(self, status=None, decided=None):
        """A user, and when `status` is given an application with that status decided at `decided`."""
        type(self).n += 1
        uid = f'p{self.n}'
        with self.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users (id, role, phone) VALUES (:i, 'customer', :p)"),
                      {'i': uid, 'p': f'+2507886{self.n:05d}'})
            if status:
                c.execute(sa.text(
                    "INSERT INTO couriers (user_id, full_name, vehicle, payout_phone, status, submitted_at, decided_at, "
                    "decision_reason) VALUES (:i, 'Test Courier', 'motorbike', :p, :s, :t, :d, :r)"),
                    {'i': uid, 'p': f'+2507886{self.n:05d}', 's': status, 't': NOW - days(400), 'd': decided,
                     'r': 'blurry ID' if status == 'rejected' else None})
        return uid

    def upload(self, owner, uploaded, kind='id'):
        with self.engine.begin() as c:
            return c.execute(sa.text(
                "INSERT INTO uploaded_files (owner_id, kind, content_type, size_bytes, sha256, data, uploaded_at) "
                "VALUES (:o, :k, 'image/jpeg', :s, 'x', :d, :t) RETURNING id"),
                {'o': owner, 'k': kind, 's': len(JPEG), 'd': JPEG, 't': uploaded}).scalar()

    def attach(self, courier, file_id, kind='id'):
        with self.engine.begin() as c:
            c.execute(sa.text("INSERT INTO courier_documents (courier_id, kind, file_ref, uploaded_at) "
                              "VALUES (:c, :k, :r, :t)"), {'c': courier, 'k': kind, 'r': f'upload:{file_id}', 't': NOW})

    def applicant(self, status, decided, uploaded=None):
        """An application with all three photos attached."""
        who = self.person(status, decided)
        for kind in ('id', 'licence', 'selfie'):
            self.attach(who, self.upload(who, uploaded or decided or NOW - days(500), kind), kind)
        return who

    def files(self, owner=None):
        with self.engine.connect() as c:
            if owner:
                return c.execute(sa.text('SELECT COUNT(*) FROM uploaded_files WHERE owner_id = :o'), {'o': owner}).scalar()
            return c.execute(sa.text('SELECT COUNT(*) FROM uploaded_files')).scalar()

    def refs(self, owner):
        with self.engine.connect() as c:
            return c.execute(sa.text('SELECT COUNT(*) FROM courier_documents WHERE courier_id = :o'), {'o': owner}).scalar()

    def application(self, owner):
        with self.engine.connect() as c:
            return c.execute(sa.text('SELECT status, full_name, decision_reason FROM couriers WHERE user_id = :o'),
                             {'o': owner}).one()

    def purge(self, cfg=CFG):
        return retention.purge_courier_photos(self.engine, NOW, cfg)

    # --- rejected applicants ----------------------------------------------------------------------------
    def test_a_rejected_applicants_photos_go_after_the_window_and_the_decision_stays(self):
        who = self.applicant('rejected', NOW - days(31))
        self.assertEqual(self.purge()['rejected_photos'], 3)
        self.assertEqual((self.files(who), self.refs(who)), (0, 0))
        self.assertEqual(tuple(self.application(who)), ('rejected', 'Test Courier', 'blurry ID'))

    def test_exactly_at_the_edge_is_kept_and_a_second_past_it_goes(self):
        edge = self.applicant('rejected', NOW - days(30))
        past = self.applicant('rejected', NOW - days(30) - timedelta(seconds=1))
        self.assertEqual(self.purge()['rejected_photos'], 3)
        self.assertEqual((self.files(edge), self.files(past)), (3, 0))

    def test_a_recently_rejected_applicant_keeps_their_photos(self):
        who = self.applicant('rejected', NOW - days(2))
        self.assertEqual(self.purge(), {'rejected_photos': 0, 'unused_photos': 0})
        self.assertEqual(self.files(who), 3)

    def test_photos_of_everyone_else_are_kept_however_old(self):
        kept = {status: self.applicant(status, NOW - days(900)) for status in ('pending', 'approved', 'suspended')}
        self.assertEqual(self.purge(), {'rejected_photos': 0, 'unused_photos': 0})
        for status, who in kept.items():
            with self.subTest(status):
                self.assertEqual((self.files(who), self.refs(who)), (3, 3))

    def test_only_the_rejected_applicants_own_files_are_removed(self):
        gone = self.applicant('rejected', NOW - days(60))
        other = self.applicant('approved', NOW - days(60))
        stranger = self.person()
        self.upload(other, NOW - days(1), 'licence')  # a fresh upload nobody points to yet
        self.upload(stranger, NOW - days(1))
        self.purge()
        self.assertEqual((self.files(gone), self.files(other), self.files(stranger)), (0, 4, 1))

    def test_a_rejected_applicant_who_applied_again_is_pending_and_keeps_new_photos(self):
        who = self.applicant('rejected', NOW - days(60))
        with self.engine.begin() as c:
            c.execute(sa.text("UPDATE couriers SET status='pending', decided_at=NULL WHERE user_id=:u"), {'u': who})
        self.purge()
        self.assertEqual(self.files(who), 3)

    def test_a_fresh_upload_made_for_a_new_application_survives_while_the_old_photos_go(self):
        who = self.applicant('rejected', NOW - days(60))
        fresh = self.upload(who, NOW - days(2))  # they came back and are about to apply again
        self.assertEqual(self.purge()['rejected_photos'], 3)
        with self.engine.connect() as c:
            left = c.execute(sa.text('SELECT id FROM uploaded_files WHERE owner_id = :o'), {'o': who}).scalars().all()
        self.assertEqual(left, [fresh])

    def test_a_fresh_upload_exactly_at_the_edge_is_kept(self):
        who = self.applicant('rejected', NOW - days(60))
        edge = self.upload(who, NOW - days(30))
        retention._purge_rejected_photos(self.engine, NOW, CFG)  # this rule alone: the unused-upload rule would take it
        with self.engine.connect() as c:
            left = c.execute(sa.text('SELECT id FROM uploaded_files WHERE owner_id = :o'), {'o': who}).scalars().all()
        self.assertEqual(left, [edge])

    def test_a_rejected_applicant_with_nothing_old_to_delete_is_not_logged(self):
        who = self.person('rejected', NOW - days(60))
        fresh = self.upload(who, NOW - days(2))
        self.attach(who, fresh)  # a reference left behind, but the photo itself is recent
        with self.assertNoLogs('kigali_eats.audit', 'INFO'):
            self.assertEqual(self.purge()['rejected_photos'], 0)
        self.assertEqual(self.refs(who), 0)  # the reference goes with the rejected application

    def test_someone_who_applies_again_while_the_purge_waits_keeps_their_photos(self):
        who = self.applicant('rejected', NOW - days(60))
        holder = self.engine.connect()
        outcome = {}
        try:
            transaction = holder.begin()
            holder.execute(sa.text("UPDATE couriers SET status = 'pending', decided_at = NULL WHERE user_id = :u"),
                           {'u': who})  # the new application, not yet committed
            worker = threading.Thread(target=lambda: outcome.update(self.purge()))
            worker.start()
            time.sleep(0.5)  # the purge has found the person and is waiting for their row
            transaction.commit()
            worker.join(15)
        finally:
            holder.close()
        self.assertFalse(worker.is_alive())
        self.assertEqual(outcome['rejected_photos'], 0)
        self.assertEqual(self.files(who), 3)

    def test_after_the_purge_the_old_references_cannot_be_reused_and_the_admin_sees_no_photo(self):
        who = self.applicant('rejected', NOW - days(60))
        with self.engine.connect() as c:
            ref = c.execute(sa.text("SELECT file_ref FROM courier_documents WHERE courier_id=:u AND kind='id'"),
                            {'u': who}).scalar()
        self.purge()
        with self.engine.connect() as c:
            with self.assertRaises(ValueError):
                documents.check_refs(c, who, {'id': ref})
            self.assertIsNone(documents.read_application_document(c, 'boss', who, 'id'))

    # --- uploads nobody points to --------------------------------------------------------------------------
    def test_an_unused_upload_goes_after_its_window_and_not_before(self):
        who = self.person()
        old = self.upload(who, NOW - days(8))
        edge = self.upload(who, NOW - days(7))
        fresh = self.upload(who, NOW - days(1))
        self.assertEqual(self.purge()['unused_photos'], 1)
        with self.engine.connect() as c:
            left = set(c.execute(sa.text('SELECT id FROM uploaded_files')).scalars())
        self.assertEqual(left, {edge, fresh})
        self.assertNotIn(old, left)

    def test_an_upload_an_application_points_to_is_never_unused(self):
        pending = self.applicant('pending', NOW - days(1), uploaded=NOW - days(400))
        approved = self.applicant('approved', NOW - days(300), uploaded=NOW - days(400))
        self.assertEqual(self.purge()['unused_photos'], 0)
        self.assertEqual((self.files(pending), self.files(approved)), (3, 3))

    def test_a_replaced_application_leaves_unused_uploads_that_then_go(self):
        who = self.applicant('pending', NOW - days(1), uploaded=NOW - days(20))
        with self.engine.begin() as c:  # applying again replaces the references; the old uploads are left over
            c.execute(sa.text('DELETE FROM courier_documents WHERE courier_id = :u'), {'u': who})
        self.assertEqual(self.purge()['unused_photos'], 3)
        self.assertEqual(self.files(who), 0)

    def test_many_unused_uploads_go_in_small_batches(self):
        who = self.person()
        for n in range(7):
            self.upload(who, NOW - days(10) - timedelta(minutes=n))
        self.upload(who, NOW - days(1))
        self.assertEqual(retention.purge_courier_photos(self.engine, NOW, CFG, batch=3)['unused_photos'], 7)
        self.assertEqual(self.files(who), 1)

    def test_a_batch_must_be_a_positive_whole_number(self):
        for bad in (0, -1, 2.5, None, '5', True):
            with self.subTest(bad), self.assertRaises(ValueError):
                retention.purge_courier_photos(self.engine, NOW, CFG, batch=bad)

    # --- the trace and the callers ---------------------------------------------------------------------------
    def test_each_removal_is_logged_without_personal_data(self):
        who = self.applicant('rejected', NOW - days(60))
        stray = self.person()
        self.upload(stray, NOW - days(30))
        with self.assertLogs('kigali_eats.audit', 'INFO') as logs:
            self.purge()
        lines = {r.fields['event']: r.fields for r in logs.records if r.fields.get('kind') == 'retention'}
        self.assertEqual((lines['application_photos_purged']['courier_id'], lines['application_photos_purged']['new']), (who, 3))
        self.assertEqual(lines['unused_photos_purged']['new'], 1)
        text = ' '.join(logs.output)
        self.assertNotIn('Test Courier', text)
        self.assertNotIn('blurry', text)
        self.assertNotIn('+25078', text)

    def test_nothing_removed_means_nothing_logged(self):
        self.applicant('approved', NOW - days(5))
        with self.assertNoLogs('kigali_eats.audit', 'INFO'):
            self.purge()

    def test_run_all_does_everything_and_a_failure_in_one_part_does_not_stop_the_others(self):
        self.applicant('rejected', NOW - days(60))
        with self.engine.begin() as c:
            c.execute(sa.text('SET LOCAL session_replication_role = replica'))
            c.execute(sa.text('DELETE FROM auth_events'))
            c.execute(sa.text("INSERT INTO auth_events (phone, event, created_at) VALUES ('+250788600001','signed_in', :t)"),
                      {'t': NOW - days(400)})
        self.assertEqual(retention.run_all(self.engine, NOW, CFG),
                         {'auth_events': 1, 'rejected_photos': 3, 'unused_photos': 0, 'courier_positions': 0,
                          'notifications': 0})
        self.applicant('rejected', NOW - days(60))
        with mock.patch.object(retention, 'purge_auth_events', side_effect=RuntimeError('boom')):
            with self.assertRaises(RuntimeError):
                retention.run_all(self.engine, NOW, CFG)
        self.assertEqual(self.files(), 0)  # the photos were removed anyway

    def test_when_two_jobs_fail_the_first_failure_is_the_one_raised(self):
        with mock.patch.object(retention, 'purge_auth_events', side_effect=RuntimeError('first')), \
                mock.patch.object(retention, 'purge_courier_photos', side_effect=KeyError('second')):
            with self.assertRaisesRegex(RuntimeError, 'first'):
                retention.run_all(self.engine, NOW, CFG)

    def test_the_sweep_command_removes_photos_and_says_so(self):
        who = self.applicant('rejected', NOW - days(60))
        out = io.StringIO()
        code = sweep.main([], env={'KE_DATABASE_URL': self.url}, out=out, clock=lambda: NOW)
        self.assertEqual(code, 0, out.getvalue())
        self.assertIn('3 photos of rejected applicants and 0 unused photos removed', out.getvalue())
        self.assertEqual(self.files(who), 0)

    def test_the_running_server_removes_photos_too(self):
        who = self.applicant('rejected', NOW - days(60))
        runner = sweep.BackgroundSweep(self.engine, PaymentsConfig(payment_timeout_seconds=120), 0.05, lambda: NOW,
                                       retention_cfg=CFG, purge_every=3600)
        runner.start()
        try:
            end = time.monotonic() + 10
            while time.monotonic() < end and self.files(who):
                time.sleep(0.02)
        finally:
            runner.stop()
        self.assertEqual(self.files(who), 0)


if __name__ == '__main__':
    unittest.main()
