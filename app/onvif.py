"""Tiny ONVIF helper: LAN discovery (WS-Discovery) and RTSP stream URIs."""
import base64
import datetime as dt
import hashlib
import os
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
import uuid


def discover(timeout=3.0):
    msg = ('<?xml version="1.0" encoding="UTF-8"?>'
           '<e:Envelope xmlns:e="http://www.w3.org/2003/05/soap-envelope" '
           'xmlns:w="http://schemas.xmlsoap.org/ws/2004/08/addressing" '
           'xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery" '
           'xmlns:dn="http://www.onvif.org/ver10/network/wsdl">'
           '<e:Header><w:MessageID>uuid:%s</w:MessageID>'
           '<w:To e:mustUnderstand="true">urn:schemas-xmlsoap-org:ws:2005:04:discovery</w:To>'
           '<w:Action e:mustUnderstand="true">http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe</w:Action>'
           '</e:Header><e:Body><d:Probe><d:Types>dn:NetworkVideoTransmitter</d:Types></d:Probe></e:Body>'
           '</e:Envelope>') % uuid.uuid4()
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
    s.settimeout(0.5)
    found = {}
    s.sendto(msg.encode(), ('239.255.255.250', 3702))
    end = dt.datetime.now() + dt.timedelta(seconds=timeout)
    while dt.datetime.now() < end:
        try:
            data, addr = s.recvfrom(65535)
        except socket.timeout:
            continue
        txt = data.decode(errors='replace')
        m = re.search(r'XAddrs>([^<]+)<', txt)
        xaddr = m.group(1).split()[0] if m else 'http://%s/onvif/device_service' % addr[0]
        names = re.findall(r'onvif://www\.onvif\.org/name/(\S+)', txt)
        found[addr[0]] = {'host': addr[0], 'xaddr': xaddr,
                          'name': urllib.parse.unquote(names[0]) if names else addr[0]}
    s.close()
    return sorted(found.values(), key=lambda d: socket.inet_aton(d['host']))


def _security(user, password):
    nonce = os.urandom(16)
    created = dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    digest = base64.b64encode(hashlib.sha1(nonce + created.encode() + password.encode()).digest()).decode()
    return ('<s:Header><Security s:mustUnderstand="1" xmlns="http://docs.oasis-open.org/wss/2004/01/'
            'oasis-200401-wss-wssecurity-secext-1.0.xsd"><UsernameToken><Username>%s</Username>'
            '<Password Type="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-'
            'profile-1.0#PasswordDigest">%s</Password><Nonce EncodingType="http://docs.oasis-open.org/'
            'wss/2004/01/oasis-200401-soap-message-security-1.0#Base64Binary">%s</Nonce>'
            '<Created xmlns="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-'
            'utility-1.0.xsd">%s</Created></UsernameToken></Security></s:Header>'
            % (_esc(user), digest, base64.b64encode(nonce).decode(), created))


def _esc(s):
    return s.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')


def _soap(url, body, user, password):
    env = ('<?xml version="1.0" encoding="UTF-8"?><s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope">'
           + (_security(user, password) if user else '') + '<s:Body>' + body + '</s:Body></s:Envelope>')
    req = urllib.request.Request(url, data=env.encode(),
                                 headers={'Content-Type': 'application/soap+xml; charset=utf-8'})
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            return r.read().decode(errors='replace')
    except urllib.error.HTTPError as e:
        txt = e.read().decode(errors='replace')
        if 'NotAuthorized' in txt or e.code in (400, 401):
            raise RuntimeError('ONVIF login failed (check username/password and camera clock)')
        raise RuntimeError('ONVIF error %s' % e.code)


def stream_channels(host, port, user, password):
    dev = 'http://%s:%s/onvif/device_service' % (host, port or 80)
    caps = _soap(dev, '<GetCapabilities xmlns="http://www.onvif.org/ver10/device/wsdl">'
                      '<Category>Media</Category></GetCapabilities>', user, password)
    m = re.search(r'<[^>]*Media>.*?<[^>]*XAddr>([^<]+)<', caps, re.S)
    media = m.group(1).strip() if m else dev
    prof = _soap(media, '<GetProfiles xmlns="http://www.onvif.org/ver10/media/wsdl"/>', user, password)
    profiles = re.findall(r'<[^>]*Profiles[^>]*token="([^"]+)"[^>]*>.*?<[^>]*Name>([^<]*)<', prof, re.S)
    chans = []
    for token, name in profiles:
        body = ('<GetStreamUri xmlns="http://www.onvif.org/ver10/media/wsdl"><StreamSetup>'
                '<Stream xmlns="http://www.onvif.org/ver10/schema">RTP-Unicast</Stream>'
                '<Transport xmlns="http://www.onvif.org/ver10/schema"><Protocol>RTSP</Protocol></Transport>'
                '</StreamSetup><ProfileToken>%s</ProfileToken></GetStreamUri>' % _esc(token))
        r = _soap(media, body, user, password)
        # Match the <Uri> element itself, not the <MediaUri> around it: some
        # cameras put a line break after <MediaUri>, which would read as an empty URI.
        u = re.search(r'<(?:[\w.-]+:)?Uri>\s*(?:<!\[CDATA\[)?\s*([^<\]\s]+)', r)
        if u:
            uri = u.group(1).replace('&amp;', '&')
            chans.append({'name': name or token, 'main': uri, 'sub': uri})
    return chans
