"""Local QR pairing payloads and the public setup HTTP routes."""
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
import sys,tempfile,threading,unittest
from unittest.mock import patch
from xml.etree import ElementTree
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import qrcode
from scripts.webphone import qr_svg,setup_handler

class PairingTests(unittest.TestCase):
    def test_real_qr_encoder_receives_exact_link(self):
        original=qrcode.QRCode.add_data
        links=[]
        def capture(instance,data,*args,**kwargs):
            links.append(data)
            return original(instance,data,*args,**kwargs)
        with patch.object(qrcode.QRCode,'add_data',capture):
            svg=qr_svg('https://192.168.1.13:9443/')
        self.assertEqual(links,['https://192.168.1.13:9443/'])
        root=ElementTree.fromstring(svg)
        self.assertTrue(root.tag.endswith('svg'))
        self.assertTrue(any(item.tag.endswith('path') for item in root.iter()))

    def test_setup_qr_routes_preserve_custom_ports_and_hide_private_files(self):
        with tempfile.TemporaryDirectory() as directory:
            cert=Path(directory)/'public.crt';cert.write_bytes(b'PUBLIC TEST CERTIFICATE')
            original=qr_svg;links=[]
            def capture(url):
                links.append(url);return original(url)
            with patch('scripts.webphone.qr_svg',side_effect=capture):
                handler=setup_handler(cert,'192.168.1.13',9443,9080)
            self.assertEqual(links,['http://192.168.1.13:9080/','https://192.168.1.13:9443/'])
            server=ThreadingHTTPServer(('127.0.0.1',0),handler)
            worker=threading.Thread(target=server.serve_forever,daemon=True);worker.start()
            def get(path):
                client=HTTPConnection(*server.server_address,timeout=3)
                try:
                    client.request('GET',path);response=client.getresponse()
                    return response.status,response.getheader('Content-Type'),response.read()
                finally:client.close()
            try:
                status,mime,body=get('/')
                self.assertEqual(status,200);self.assertIn(b'/pairing.svg',body)
                self.assertIn(b'http://192.168.1.13:9080/',body)
                for path in ('/pairing.svg','/call-qr.svg'):
                    status,mime,body=get(path)
                    self.assertEqual((status,mime),(200,'image/svg+xml'))
                    ElementTree.fromstring(body)
                self.assertEqual(get('/vani-local-ca.crt')[2],b'PUBLIC TEST CERTIFICATE')
                for path in ('/ca.key','/server.key','/api/monitor'):
                    self.assertEqual(get(path)[0],404)
            finally:server.shutdown();server.server_close();worker.join()

if __name__=='__main__':unittest.main()
