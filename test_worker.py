import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from automation import worker as w


class GitHubErrors(unittest.TestCase):
    @patch.object(w.subprocess, 'run')
    def test_sanitized_diagnostics(self, run):
        for stderr, reason in [
            ('net/http: TLS handshake timeout', 'network or TLS failure'),
            ('Post "https://api.github.com/graphql": EOF', 'network or TLS failure'),
            ('gh: Bad credentials (HTTP 401)', 'authentication required'),
            ('gh auth login', 'authentication required'),
            ('gh: Forbidden (HTTP 403)', 'access forbidden (HTTP 403)'),
            ('API rate limit exceeded (HTTP 403)', 'GitHub rate limit reached'),
            ('gh: Not Found (HTTP 404)', 'resource missing or inaccessible (HTTP 404)'),
            ('unknown', 'GitHub CLI request failed'),
        ]:
            with self.subTest(stderr=stderr):
                run.return_value = w.subprocess.CompletedProcess([], 1, 'private output',
                                                                 stderr + ' private detail')
                with self.assertRaises(RuntimeError) as error:
                    w.api('user')
                self.assertEqual(str(error.exception), 'GitHub GET user: ' + reason)
        run.side_effect = w.subprocess.TimeoutExpired(['private detail'], 45)
        with self.assertRaises(RuntimeError) as error:
            w.api('user')
        self.assertEqual(str(error.exception), 'GitHub GET user: request timed out')


class Queue(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.execute('create table runs(id integer primary key, job, attempts, result)')
        self.user = dict(id=w.OWNER)
        self.repo = dict(private=True, owner=self.user, has_issues=True, archived=False,
                         full_name=w.REPO)
        self.items = []
        self.comments = []
        self.break_post = False
        self.break_close = False
        for p in [patch.object(w, 'STATE', Path(tmp.name)), patch.object(w, 'api', self.api),
                  patch.dict(w.os.environ, ONI_ADVISE='0')]:
            p.start()
            self.addCleanup(p.stop)

    def api(self, url, method='GET', **data):
        if url == 'user':
            return self.user
        if url == 'repos/' + w.REPO:
            return self.repo
        if method == 'GET':
            if '/comments?' in url:
                return self.comments
            return self.items
        if method == 'PATCH':
            if self.break_close:
                raise RuntimeError()
            self.items.pop(0)
        elif url.endswith('/comments'):
            if self.break_post:
                raise RuntimeError()
            self.comments.append(dict(data, user=self.user))
        else:
            self.items.append(dict(data, number=len(self.items)+1, user=self.user))

    def test_seed_and_filters(self):
        w.tick(self.db, True)
        w.tick(self.db, True)
        self.assertEqual([w.kind(i) for i in self.items], list(w.KINDS))
        for fields in [dict(user=dict(id=0)), dict(body='echo secret'), dict(pull_request={}),
                       dict(title='[oni-v1] smoke; id')]:
            self.assertIsNone(w.kind(dict(self.items[0], **fields)))
        self.repo['private'] = False
        with self.assertRaises(RuntimeError):
            w.tick(self.db)

    @patch.object(w, 'execute', return_value={'status': 'passed'})
    def test_retry_upload_and_close(self, run):
        w.tick(self.db, True)
        self.break_post = True
        with self.assertRaises(RuntimeError):
            w.tick(self.db)
        self.break_post, self.break_close = False, True
        with self.assertRaises(RuntimeError):
            w.tick(self.db)
        self.break_close = False
        w.tick(self.db)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(len(self.comments), 1)
        self.assertEqual(len(self.items), 2)

    @patch.object(w, 'execute', side_effect=OSError('private'))
    def test_limit(self, run):
        w.tick(self.db, True)
        for _ in range(3):
            w.tick(self.db)
        self.assertEqual(run.call_count, 3)
        self.assertIn('failed', self.comments[0]['body'])
        self.assertNotIn('private', self.comments[0]['body'])

    def test_redact(self):
        data = dict(simulation_libraries=[dict(sha256='a'*64, relative_path='secret')],
                    sim_import_matches=[dict(entry='secret', by_library={'secret':'exported'})],
                    missing=['initial_save'], game_directory='secret', steam_build_id='secret')
        result = w.summarize(data)
        self.assertEqual(result['status'], 'passed')
        self.assertNotIn('secret', json.dumps(result))
        data['sim_import_matches'] = []
        self.assertEqual(w.summarize(data)['status'], 'blocked')

    def test_smoke(self):
        w.tick(self.db, True)
        w.tick(self.db)
        self.assertIn('"status": "passed"', self.comments[0]['body'])
