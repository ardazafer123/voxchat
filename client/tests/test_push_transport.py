import asyncio
import json
import unittest

from live.push_transport import PushConnection


class FakeSocket:
    def __init__(self):
        self.incoming = asyncio.Queue()

    def __aiter__(self):
        return self

    async def __anext__(self):
        value = await self.incoming.get()
        if value is None:
            raise StopAsyncIteration
        return json.dumps(value)

    async def send(self, text):
        packet = json.loads(text)
        # A notification arrives between request and matching response.
        await self.incoming.put({'method': 3001, 'dataType': 'party-event'})
        await self.incoming.put({'method': packet['method'], 'tranId': packet['tranId'], 'returnCode': 0})

    async def close(self):
        await self.incoming.put(None)


class PushTransportTest(unittest.IsolatedAsyncioTestCase):
    async def test_interleaved_event_is_not_lost_during_request(self):
        connection = PushConnection('fake', '123')
        connection.ws = FakeSocket()
        connection._reader = asyncio.create_task(connection._read())
        try:
            result = await connection.request(lambda t: json.dumps({'method': 1003, 'tranId': t}))
            self.assertEqual(result['returnCode'], 0)
            self.assertEqual((await connection.receive(.1))['dataType'], 'party-event')
        finally:
            await connection.close()

    async def test_disconnect_wakes_event_consumer(self):
        connection = PushConnection('fake', '123')
        connection.ws = FakeSocket()
        connection._reader = asyncio.create_task(connection._read())
        await connection.ws.close()
        with self.assertRaisesRegex(RuntimeError, 'closed'):
            await connection.receive(.5)
        await connection.close()

    async def test_overflow_fails_instead_of_silently_losing_signaling(self):
        connection = PushConnection('fake', '123')
        connection.ws = FakeSocket()
        connection.events = asyncio.Queue(maxsize=1)
        connection._reader = asyncio.create_task(connection._read())
        for _ in range(2):
            await connection.ws.incoming.put({'method': 3001})
        await connection._reader
        with self.assertRaisesRegex(RuntimeError, 'QueueFull'):
            await connection.receive(.5)
        await connection.close()


class PushTlsTest(unittest.TestCase):
    def test_bundled_context_trusts_only_shipped_certs(self):
        import ssl
        from live.push_transport import tls_context
        context = tls_context()
        self.assertEqual(sorted(c['subject'][-1][0][1] for c in context.get_ca_certs()),
                         ['COMODO RSA Certification Authority', 'COMODO RSA Domain Validation Secure Server CA'])
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)

    def test_bootstrap_falls_back_to_system_store_only_for_certificate_errors(self):
        import ssl
        import urllib.error
        from unittest.mock import patch
        from live import push_transport
        from live.transport import Response
        record = Response(200, {'fqdn': 'xx-pushcl.np.communication.playstation.net'}, {})
        bad_cert = urllib.error.URLError(ssl.SSLCertVerificationError('unable to get issuer certificate'))
        with patch.object(push_transport, 'get_url', side_effect=[bad_cert, record]) as get:
            data, context = push_transport.bootstrap('token')
        self.assertEqual(data['fqdn'], 'xx-pushcl.np.communication.playstation.net')
        self.assertEqual(len(get.call_args_list), 2)
        first, second = (call.kwargs['context'] for call in get.call_args_list)
        self.assertIsNot(first, second)
        self.assertIs(context, second)  # the socket then uses the context that worked
        with patch.object(push_transport, 'get_url', side_effect=urllib.error.URLError('offline')):
            with self.assertRaises(urllib.error.URLError):
                push_transport.bootstrap('token')
