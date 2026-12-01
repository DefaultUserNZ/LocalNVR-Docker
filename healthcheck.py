"""Docker HEALTHCHECK: the server answers its device list over HTTP or HTTPS."""
import os
import ssl
import sys
import urllib.request

port = os.environ.get('LOCALNVR_PORT', '8765')
tls = os.environ.get('LOCALNVR_TLS', '0').lower() in ('1', 'true', 'yes', 'on')
url = '%s://127.0.0.1:%s/api/devices' % ('https' if tls else 'http', port)
ctx = ssl._create_unverified_context() if tls else None  # self-signed certificate
try:
    req = urllib.request.Request(url, headers={'Host': 'localhost:' + port})
    urllib.request.urlopen(req, timeout=4, context=ctx).read()
except Exception as e:  # noqa: BLE001
    print(e)
    sys.exit(1)
