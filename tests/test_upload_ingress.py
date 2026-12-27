"""Upload transport policy: reject unauthorised/remote amplification before reading."""
from io import RawIOBase
import unittest
from unittest.mock import patch

from flask import Flask, g, request
from werkzeug.test import EnvironBuilder

from app import upload_ingress as ingress
from app.settings_limits import MIB


class Generated(RawIOBase):
    def __init__(self, length):
        self.remaining = length
        self.total = 0
        self.chunk = b'x' * MIB

    def readable(self):
        return True

    def read(self, n=-1):
        assert 0 <= n <= MIB
        n = min(n, self.remaining)
        self.remaining -= n
        self.total += n
        return self.chunk[:n]

    def readinto(self, buffer):
        data = self.read(min(len(buffer), MIB))
        buffer[:len(data)] = data
        return len(data)


class UploadIngressTests(unittest.TestCase):
    def setUp(self):
        app = self.app = Flask(__name__)
        app.config.update(SECRET_KEY='test-only', MAX_CONTENT_LENGTH=512 * MIB,
                          UPLOAD_LIMIT_MIB=0, UPLOAD_RESOURCE_STREAMING_ENABLED=True,
                          DOCUMENT_ROOT='/test-only')

        @app.before_request
        def test_actor():
            g.user = {'id': 1} if request.headers.get('X-Test-Actor') == 'true' else None

        app.before_request(ingress.limit_resource_streaming_upload)
        app.teardown_request(ingress.release_resource_streaming_upload)

        def consume():
            total = 0
            while block := request.stream.read(MIB):
                total += len(block)
            return str(total)

        app.add_url_rule('/amazon', endpoint=ingress.AMAZON_ENDPOINT, view_func=consume, methods=['POST'])
        app.add_url_rule('/other', endpoint='other', view_func=consume, methods=['POST'])
        self.client = app.test_client(use_cookies=False)
        self.cookie = app.session_interface.get_signing_serializer(app).dumps({'_csrf_token': 'token'})

    def send(self, length=513 * MIB, *, remote='127.0.0.1', host='127.0.0.1:8765', path='/amazon',
             actor='true', token='token', extra=None, unknown=False, feature=True, budget=600 * MIB):
        env = EnvironBuilder(path=path, method='POST', base_url='http://' + host,
                             content_type='multipart/form-data; boundary=generated').get_environ()
        generated = Generated(length)
        env.update({'wsgi.input': generated, 'CONTENT_LENGTH': str(length), 'REMOTE_ADDR': remote,
                    'HTTP_X_TEST_ACTOR': actor, 'HTTP_X_CSRF_TOKEN': token,
                    'HTTP_COOKIE': 'session=' + self.cookie,
                    'HTTP_USER_AGENT': 'Mozilla/5.0 SimpleOffice4Me-Android/test'})
        if unknown:
            env.pop('CONTENT_LENGTH')
        if extra:
            env.update(extra)
        with patch.object(ingress, 'has_feature', return_value=feature), \
             patch.object(ingress, 'available_upload_bytes', return_value=budget):
            response = self.client.open(self.app.request_class(env))
        return response, generated.total

    def test_local_unlimited_mode_uses_storage_budget_and_retains_other_guards(self):
        response, count = self.send()
        self.assertEqual((200, 513 * MIB), (response.status_code, count))
        for options in ({'actor':'false'}, {'feature':False}, {'token':''}, {'path':'/other'},
                        {'remote':'192.0.2.3'}, {'host':'localhost:5000'},
                        {'extra': {'HTTP_X_FORWARDED_FOR':'127.0.0.1'}},
                        {'extra': {'werkzeug.proxy_fix.orig': {'REMOTE_ADDR':'192.0.2.3'}}}):
            with self.subTest(options=options):
                response, count = self.send(**options)
                self.assertEqual((413, 0), (response.status_code, count))
        self.assertEqual((411, 0), self.result(self.send(unknown=True)))
        self.assertEqual((411, 0), self.result(self.send(extra={'HTTP_TRANSFER_ENCODING':'chunked'})))
        self.assertEqual((413, 0), self.result(self.send(budget=512*MIB)))
        # Failure and success release the single slot.
        self.assertEqual((200, 257*MIB), self.result(self.send(257*MIB)))
        self.app.config['UPLOAD_LIMIT_MIB'] = 256
        self.app.config['MAX_CONTENT_LENGTH'] = 256*MIB
        self.assertEqual((413, 0), self.result(self.send(257*MIB)))
        self.app.config['UPLOAD_LIMIT_MIB'] = 0
        self.app.config['MAX_CONTENT_LENGTH'] = 512*MIB
        self.app.config['UPLOAD_RESOURCE_STREAMING_ENABLED'] = False
        self.assertEqual((413, 0), self.result(self.send()))

    @staticmethod
    def result(result):
        response, count = result
        return response.status_code, count

    def test_busy_slot_released_for_later_upload(self):
        self.assertTrue(ingress._SLOT.acquire(blocking=False))
        try:
            self.assertEqual((503, 0), self.result(self.send()))
        finally:
            ingress._SLOT.release()
        self.assertEqual((200, 1*MIB), self.result(self.send(1*MIB)))

    def test_disk_reserve(self):
        from types import SimpleNamespace
        with patch.object(ingress.tempfile, 'gettempdir', return_value='/tmp'), \
             patch.object(ingress.os, 'stat', side_effect=[SimpleNamespace(st_dev=1),SimpleNamespace(st_dev=1)]), \
             patch.object(ingress.shutil,'disk_usage',side_effect=[SimpleNamespace(free=1656*MIB),SimpleNamespace(free=1456*MIB)]):
            self.assertEqual(600*MIB, ingress.available_upload_bytes('/documents'))
        with patch.object(ingress.tempfile, 'gettempdir', return_value='/tmp'), \
             patch.object(ingress.os, 'stat', side_effect=[SimpleNamespace(st_dev=1),SimpleNamespace(st_dev=2)]), \
             patch.object(ingress.shutil,'disk_usage',return_value=SimpleNamespace(free=1656*MIB)):
            self.assertEqual(700*MIB, ingress.available_upload_bytes('/documents'))
