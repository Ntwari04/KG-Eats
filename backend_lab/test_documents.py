"""Courier document uploads (app/documents.py, migration 0010, config/documents.json).

Photos of an ID, a licence and a selfie are stored in the database, checked by what the bytes
are (not by the file name or the type the browser claims), limited in size and count, and
only ever readable by an admin. The pure tests always run; the database tests need Postgres.
"""
import base64
import json
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path

import pg_testdb

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import documents  # noqa: E402
from app.documents import DocumentsConfig, UnsupportedType, UploadError, UploadTooLarge  # noqa: E402

if pg_testdb.AVAILABLE:
    import sqlalchemy as sa
    from app import kyc

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
# A real 1x1 picture of each kind, so the same bytes also work in a browser.
PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==')
JPEG = base64.b64decode('/9j/4AAQSkZJRgABAQEASABIAAD/2wBDAP//////////////////////////////////////////////////////////////////////////////////////wgALCAABAAEBAREA/8QAFBABAAAAAAAAAAAAAAAAAAAAAP/aAAgBAQABPxA=')
WEBP = b'RIFF' + (26).to_bytes(4, 'little') + b'WEBPVP8 ' + b'\x00' * 18
CFG = DocumentsConfig(max_bytes=1000, max_files_per_user=4, allowed_types=('image/jpeg', 'image/png', 'image/webp'))


class PureTests(unittest.TestCase):
    def test_the_type_comes_from_the_bytes(self):
        self.assertEqual(documents.sniff_type(PNG), 'image/png')
        self.assertEqual(documents.sniff_type(JPEG), 'image/jpeg')
        self.assertEqual(documents.sniff_type(WEBP), 'image/webp')

    def test_limits_are_shown_in_plain_units(self):
        for n, label in ((3_000_000, '3 MB'), (8_000_000, '8 MB'), (1_500_000, '1.5 MB'), (800_000, '800 KB'), (1000, '1 KB')):
            self.assertEqual(documents.size_label(n), label)

    def test_things_that_are_not_pictures_have_no_type(self):
        for label, data in {'html': b'<html><script>alert(1)</script>', 'svg': b'<svg xmlns="http://www.w3.org/2000/svg"/>',
                            'pdf': b'%PDF-1.7 ...', 'exe': b'MZ\x90\x00', 'empty': b'', 'text': b'hello',
                            'png name only': b'not really a png', 'short png header': PNG[:6],
                            'riff but not webp': b'RIFF\x00\x00\x00\x00WAVEfmt ',
                            'gif': b'GIF89a\x01\x00\x01\x00'}.items():
            with self.subTest(label):
                self.assertIsNone(documents.sniff_type(data))

    def test_an_image_signature_after_other_bytes_does_not_count(self):
        self.assertIsNone(documents.sniff_type(b'<!--' + PNG))
        self.assertIsNone(documents.sniff_type(b'\n' + JPEG))


class ConfigTests(unittest.TestCase):
    GOOD = {'max_bytes': 3_000_000, 'max_files_per_user': 12, 'allowed_types': ['image/jpeg', 'image/png']}

    def load(self, data):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'documents.json'
            path.write_text(json.dumps(data))
            return documents.load_documents_config(path)

    def test_the_shipped_file_loads(self):
        cfg = documents.load_documents_config()
        self.assertGreater(cfg.max_bytes, 0)
        self.assertTrue(set(cfg.allowed_types) <= {'image/jpeg', 'image/png', 'image/webp'})

    def test_loader_reads_the_values(self):
        cfg = self.load(self.GOOD)
        self.assertEqual((cfg.max_bytes, cfg.max_files_per_user, cfg.allowed_types),
                         (3_000_000, 12, ('image/jpeg', 'image/png')))

    def test_bad_files_are_refused(self):
        missing = dict(self.GOOD)
        del missing['max_bytes']
        cases = {'missing': missing, 'unknown key': {**self.GOOD, 'x': 1},
                 'float size': {**self.GOOD, 'max_bytes': 1000.5}, 'string size': {**self.GOOD, 'max_bytes': '1000'},
                 'bool size': {**self.GOOD, 'max_bytes': True}, 'zero size': {**self.GOOD, 'max_bytes': 0},
                 'huge size': {**self.GOOD, 'max_bytes': 20_000_001},
                 'zero files': {**self.GOOD, 'max_files_per_user': 0},
                 'too many files': {**self.GOOD, 'max_files_per_user': 101},
                 'no types': {**self.GOOD, 'allowed_types': []},
                 'unknown type': {**self.GOOD, 'allowed_types': ['image/gif']},
                 'dangerous type': {**self.GOOD, 'allowed_types': ['image/svg+xml']},
                 'duplicate type': {**self.GOOD, 'allowed_types': ['image/png', 'image/png']},
                 'types not a list': {**self.GOOD, 'allowed_types': 'image/png'}}
        for label, data in cases.items():
            with self.subTest(label), self.assertRaises(ValueError):
                self.load(data)

    def test_errors_have_the_right_http_meaning(self):
        self.assertTrue(issubclass(UploadTooLarge, UploadError) and issubclass(UnsupportedType, UploadError))
        self.assertTrue(issubclass(UploadError, ValueError))


@unittest.skipUnless(pg_testdb.AVAILABLE, pg_testdb.SKIP_REASON)
class StoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url, cls.drop = pg_testdb.create_migrated_database()
        cls.engine = sa.create_engine(cls.url)
        with cls.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users (id, role, phone) VALUES "
                              "('a','customer','+250788400001'),('b','customer','+250788400002'),"
                              "('admin','admin','+250788400003'),('owner','restaurant','+250788400004')"))

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()
        cls.drop()

    n = 0

    def fresh(self):
        """A new customer, so one test's uploads never count against another's limit."""
        type(self).n += 1
        uid = f'fresh-{self.n}'
        with self.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users (id, role, phone) VALUES (:i,'customer',:p)"),
                      {'i': uid, 'p': f'+2507885{self.n:05d}'})
        return uid

    def store(self, who='a', kind='id', data=PNG, cfg=CFG):
        with self.engine.begin() as c:
            return documents.store_upload(c, cfg, who, kind, data, NOW)

    def count(self, who):
        with self.engine.connect() as c:
            return c.execute(sa.text('SELECT count(*) FROM uploaded_files WHERE owner_id=:o'), {'o': who}).scalar()

    def test_a_stored_file_comes_back_byte_for_byte_with_its_sniffed_type(self):
        for data, kind in ((PNG, 'image/png'), (JPEG, 'image/jpeg'), (WEBP, 'image/webp')):
            with self.subTest(kind=kind):
                stored = self.store(data=data, who=self.fresh())
                self.assertEqual((stored['content_type'], stored['size_bytes']), (kind, len(data)))
                self.assertRegex(stored['ref'], r'^upload:[0-9a-f-]{36}$')
                with self.engine.connect() as c:
                    got = documents.read_upload(c, stored['ref'])
                self.assertEqual((got['content_type'], bytes(got['data'])), (kind, data))

    def test_what_is_not_a_picture_is_refused_and_nothing_is_stored(self):
        who = self.fresh()
        for data in (b'<script>alert(1)</script>', b'%PDF-1.4', b'', b'GIF89a....'):
            with self.subTest(data=data[:8]), self.assertRaises(UnsupportedType):
                self.store(who=who, data=data)
        self.assertEqual(self.count(who), 0)

    def test_a_type_that_is_real_but_not_allowed_is_refused(self):
        only_png = DocumentsConfig(1000, 4, ('image/png',))
        who = self.fresh()
        with self.assertRaises(UnsupportedType):
            self.store(who=who, data=JPEG, cfg=only_png)
        self.assertEqual(self.store(who=who, data=PNG, cfg=only_png)['content_type'], 'image/png')

    def test_size_limit(self):
        who = self.fresh()
        at_limit = PNG + b'\x00' * (CFG.max_bytes - len(PNG))
        self.assertEqual(self.store(who=who, data=at_limit)['size_bytes'], CFG.max_bytes)
        with self.assertRaises(UploadTooLarge):
            self.store(who=who, data=at_limit + b'\x00')
        self.assertEqual(self.count(who), 1)

    def test_the_kind_must_be_one_of_the_three(self):
        for kind in ('passport', '', None, 'ID'):
            with self.subTest(kind=kind), self.assertRaises(UploadError):
                self.store(who=self.fresh(), kind=kind)

    def test_only_customers_and_couriers_may_upload(self):
        for who in ('admin', 'owner', 'nobody'):
            with self.subTest(who=who), self.assertRaises(PermissionError):
                self.store(who=who)

    def test_each_person_has_a_limit_on_stored_files(self):
        user = self.fresh()
        for _ in range(CFG.max_files_per_user):
            self.store(who=user)
        with self.assertRaises(UploadError):
            self.store(who=user)
        self.assertEqual(self.count(user), CFG.max_files_per_user)
        self.assertEqual(self.store(who=self.fresh())['size_bytes'], len(PNG))  # someone else is not affected

    def test_simultaneous_uploads_cannot_get_past_the_file_limit(self):
        user = self.fresh()
        stored, refused, errors = [], [], []
        barrier = threading.Barrier(12)

        def worker():
            try:
                with self.engine.connect() as conn:
                    barrier.wait(timeout=30)
                    with conn.begin():
                        documents.store_upload(conn, CFG, user, 'id', PNG, NOW)
                stored.append(1)
            except UploadError:
                refused.append(1)
            except Exception as exc:
                errors.append(repr(exc))

        threads = [threading.Thread(target=worker) for _ in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        self.assertEqual(errors, [])
        self.assertEqual((len(stored), len(refused)), (CFG.max_files_per_user, 12 - CFG.max_files_per_user))
        self.assertEqual(self.count(user), CFG.max_files_per_user)

    def test_a_missing_or_malformed_reference_reads_as_nothing(self):
        with self.engine.connect() as c:
            for ref in ('upload:00000000-0000-0000-0000-000000000000', 'upload:nope', 'files/id.jpg', '', None, 5):
                with self.subTest(ref=ref):
                    self.assertIsNone(documents.read_upload(c, ref))

    # --- applying with uploads ---------------------------------------------------------------------
    def apply(self, who, docs, vehicle='motorbike', require_uploads=True):
        with self.engine.begin() as c:
            return kyc.submit_application(c, who, 'Jean Claude', vehicle, '0788123456', docs, NOW,
                                          require_uploads=require_uploads)

    def refs(self, who, **kinds):
        return {kind: self.store(who=who, kind=kind)['ref'] for kind in kinds}

    def test_an_application_with_its_own_uploads_is_accepted(self):
        with self.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users (id, role, phone) VALUES ('c1','customer','+250788400011')"))
        docs = self.refs('c1', id=1, licence=1, selfie=1)
        self.assertEqual(self.apply('c1', docs)['status'], 'pending')
        with self.engine.connect() as c:
            self.assertEqual(kyc.get_application(c, 'c1')['documents'], docs)

    def test_text_references_are_refused_when_uploads_are_required_but_not_otherwise(self):
        with self.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users (id, role, phone) VALUES ('c2','customer','+250788400012'),"
                              "('c3','customer','+250788400013')"))
        text_refs = {'id': 'files/id.jpg', 'selfie': 'files/self.jpg'}
        with self.assertRaises(ValueError):
            self.apply('c2', text_refs, 'bicycle')
        with self.engine.connect() as c:
            self.assertIsNone(kyc.get_application(c, 'c2'))
        self.assertEqual(self.apply('c3', text_refs, 'bicycle', require_uploads=False)['status'], 'pending')

    def test_someone_elses_upload_or_the_wrong_kind_or_an_unknown_one_is_refused(self):
        with self.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users (id, role, phone) VALUES ('c4','customer','+250788400014')"))
        mine = self.refs('c4', id=1, selfie=1)
        theirs = self.refs(self.fresh(), id=1)
        cases = {'someone else\'s': {**mine, 'id': theirs['id']},
                 'wrong kind': {'id': mine['selfie'], 'selfie': mine['id']},
                 'unknown': {**mine, 'id': 'upload:00000000-0000-0000-0000-000000000000'},
                 'malformed': {**mine, 'id': 'upload:../../etc/passwd'}}
        for label, docs in cases.items():
            with self.subTest(label), self.assertRaises(ValueError):
                self.apply('c4', docs, 'bicycle')
        with self.engine.connect() as c:
            self.assertIsNone(kyc.get_application(c, 'c4'))
        self.assertEqual(self.apply('c4', mine, 'bicycle')['status'], 'pending')

    def test_the_same_upload_cannot_stand_for_two_documents(self):
        with self.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users (id, role, phone) VALUES ('c5','customer','+250788400015')"))
        one = self.store(who='c5', kind='id')['ref']
        with self.assertRaises(ValueError):
            self.apply('c5', {'id': one, 'selfie': one}, 'bicycle')

    def test_only_an_admin_can_read_an_applicants_document(self):
        with self.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users (id, role, phone) VALUES ('c6','customer','+250788400016')"))
        docs = self.refs('c6', id=1, selfie=1)
        self.apply('c6', docs, 'bicycle')
        with self.engine.connect() as c:
            got = documents.read_application_document(c, 'admin', 'c6', 'id')
            self.assertEqual(bytes(got['data']), PNG)
            for who in ('c6', 'a', 'owner', 'nobody'):
                with self.subTest(who=who), self.assertRaises(PermissionError):
                    documents.read_application_document(c, who, 'c6', 'id')
            self.assertIsNone(documents.read_application_document(c, 'admin', 'c6', 'licence'))  # none on file
            self.assertIsNone(documents.read_application_document(c, 'admin', 'nobody', 'id'))
            with self.assertRaises(UploadError):
                documents.read_application_document(c, 'admin', 'c6', 'passport')

    def test_a_text_reference_has_no_image_to_read(self):
        with self.engine.begin() as c:
            c.execute(sa.text("INSERT INTO users (id, role, phone) VALUES ('c7','customer','+250788400017')"))
        self.apply('c7', {'id': 'files/id.jpg', 'selfie': 'files/s.jpg'}, 'bicycle', require_uploads=False)
        with self.engine.connect() as c:
            self.assertIsNone(documents.read_application_document(c, 'admin', 'c7', 'id'))


class MigrationShapeTests(unittest.TestCase):
    @unittest.skipUnless(pg_testdb.AVAILABLE, pg_testdb.SKIP_REASON)
    def test_the_table_refuses_nonsense(self):
        url, drop = pg_testdb.create_migrated_database()
        self.addCleanup(drop)
        engine = sa.create_engine(url, poolclass=sa.pool.NullPool)
        self.addCleanup(engine.dispose)
        with engine.begin() as c:
            c.execute(sa.text("INSERT INTO users (id, role, phone) VALUES ('u','customer','+250788400020')"))
        row = {'o': 'u', 'k': 'id', 't': 'image/png', 's': 3, 'd': b'abc', 'h': 'x' * 64}
        insert = ("INSERT INTO uploaded_files (id, owner_id, kind, content_type, size_bytes, sha256, data) "
                  "VALUES (gen_random_uuid(), :o, :k, :t, :s, :h, :d)")
        with engine.begin() as c:
            c.execute(sa.text(insert), row)
        for label, change in {'bad kind': {'k': 'passport'}, 'bad type': {'t': 'text/html'},
                              'size mismatch': {'s': 4}, 'zero size': {'s': 0, 'd': b''},
                              'unknown owner': {'o': 'nobody'}}.items():
            with self.subTest(label), self.assertRaises(sa.exc.IntegrityError), engine.begin() as c:
                c.execute(sa.text(insert), {**row, **change})


if __name__ == '__main__':
    unittest.main()
