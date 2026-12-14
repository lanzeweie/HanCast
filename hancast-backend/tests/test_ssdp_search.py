import socket
import sys
from types import SimpleNamespace
from unittest.mock import Mock

from hancast_sidecar import ssdp
from hancast_sidecar.ssdp import SSDPService, SSDP_ADDR, SSDP_PORT

OWN_USN = 'uuid:11111111-1111-1111-1111-111111111111'
TV_USN = 'uuid:22222222-2222-2222-2222-222222222222'

DESCRIPTION = """<?xml version="1.0"?>
<root xmlns="urn:schemas-upnp-org:device-1-0">
  <device>
    <deviceType>urn:schemas-upnp-org:device:MediaRenderer:1</deviceType>
    <friendlyName>TV</friendlyName>
    <UDN>{udn}</UDN>
    <serviceList>
      <service>
        <serviceType>urn:schemas-upnp-org:service:AVTransport:1</serviceType>
        <controlURL>/avt</controlURL>
      </service>
    </serviceList>
  </device>
</root>"""

INTERFACES = {'virtual': ['172.18.0.1'], 'lan': ['192.168.3.20'], 'lo': ['127.0.0.1']}


def fake_sockets(monkeypatch, bind_failures=()):
    """替换 socket.socket，返回按创建顺序排列的 Mock 套接字"""
    created = []

    def create(*args, **kwargs):
        sock = Mock()
        if len(created) in bind_failures:
            sock.bind.side_effect = OSError(10049)
        created.append(sock)
        return sock

    monkeypatch.setattr(ssdp.socket, 'socket', create)
    return created


def fake_netifaces(monkeypatch):
    """netifaces 是可选依赖，测试里用假模块代替"""
    fake = SimpleNamespace(
        AF_INET=2,
        interfaces=lambda: list(INTERFACES),
        ifaddresses=lambda name: {2: [{'addr': ip} for ip in INTERFACES[name]]})
    monkeypatch.setitem(sys.modules, 'netifaces', fake)


def no_netifaces(monkeypatch):
    monkeypatch.setitem(sys.modules, 'netifaces', None)


def response(location, usn, ip):
    text = ('HTTP/1.1 200 OK\r\n'
            f'USN: {usn}\r\n'
            f'LOCATION: {location}\r\n'
            '\r\n')
    return text, (ip, SSDP_PORT)


def test_search_is_sent_on_every_interface(monkeypatch):
    # 默认路由可能不在局域网网卡上，搜索必须从每块网卡各发一遍
    service = SSDPService()
    service._search_interfaces = Mock(return_value=['192.168.3.20', '172.18.0.1'])
    service._collect_search_responses = Mock()
    created = fake_sockets(monkeypatch)

    service._send_msearch()

    assert [sock.bind.call_args.args[0] for sock in created] == [
        ('192.168.3.20', 0), ('172.18.0.1', 0)]
    for sock, ip in zip(created, ['192.168.3.20', '172.18.0.1']):
        assert sock.setsockopt.call_args.args == (
            socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(ip))
        assert [call.args[1] for call in sock.sendto.call_args_list] == [
            (SSDP_ADDR, SSDP_PORT)] * 3
        assert b'M-SEARCH * HTTP/1.1' in sock.sendto.call_args_list[0].args[0]
        assert b'ST: ssdp:all' in sock.sendto.call_args_list[-1].args[0]
        sock.close.assert_called_once()
    service._collect_search_responses.assert_called_once_with(created, ssdp.SSDP_MX + 1)


def test_interface_that_cannot_be_bound_is_skipped(monkeypatch):
    service = SSDPService()
    service._search_interfaces = Mock(return_value=['172.18.0.1', '192.168.3.20'])
    service._collect_search_responses = Mock()
    created = fake_sockets(monkeypatch, bind_failures=(0,))

    service._send_msearch()

    virtual, lan = created
    assert virtual.sendto.call_count == 0
    virtual.close.assert_called_once()
    assert lan.sendto.call_count == 3


def test_search_interfaces_are_all_non_loopback_addresses(monkeypatch):
    # 不按默认路由或网关挑网卡，否则默认路由不在局域网时局域网网卡会被漏掉
    fake_netifaces(monkeypatch)
    service = SSDPService()
    service.ip_list = [('172.18.0.1', '255.255.255.252')]

    assert service._search_interfaces() == ['172.18.0.1', '192.168.3.20']


def test_search_interfaces_fall_back_to_listener_list(monkeypatch):
    no_netifaces(monkeypatch)
    service = SSDPService()
    service.ip_list = [('172.18.0.1', '255.255.255.252'), ('192.168.3.20', '255.255.255.0')]

    assert service._search_interfaces() == ['172.18.0.1', '192.168.3.20']


def test_search_interfaces_fall_back_to_gateways_before_the_listener_is_ready(monkeypatch):
    no_netifaces(monkeypatch)
    service = SSDPService()
    service.ip_list = []
    service._get_all_interfaces = Mock(return_value=[('192.168.3.20', '255.255.255.0')])

    assert service._search_interfaces() == ['192.168.3.20']


def test_responses_are_deduplicated_by_location(monkeypatch):
    # 同一份描述会被每条 USN 各应答一次，只取一次；收齐后再解析
    service = SSDPService()
    service._running = True
    lan, virtual = Mock(), Mock()
    lan.recvfrom.side_effect = [
        response('http://192.168.3.205:9197/dmr', 'uuid:tv::upnp:rootdevice', '192.168.3.205'),
        response('http://192.168.3.205:9197/dmr',
                 'uuid:tv::urn:schemas-upnp-org:device:MediaRenderer:1', '192.168.3.205')]
    virtual.recvfrom.side_effect = [
        response('http://192.168.3.144:49152/description.xml', 'uuid:box', '192.168.3.144')]
    for sock in (lan, virtual):
        sock.recvfrom.side_effect = [(text.encode(), addr) for text, addr in sock.recvfrom.side_effect]
    ready = iter([[lan, virtual], [lan]])
    monkeypatch.setattr(ssdp.select, 'select', lambda socks, _w, _x, _t: (next(ready, []), [], []))
    clock = Mock()
    clock.time.side_effect = [0, 0.3, 0.6, 0.9, 1.2]
    monkeypatch.setattr(ssdp, 'time', clock)
    parse = Mock()
    monkeypatch.setattr(service, '_parse_response', parse)

    service._collect_search_responses([lan, virtual], 1.0)

    assert [call.args[1] for call in parse.call_args_list] == [
        ('192.168.3.205', SSDP_PORT), ('192.168.3.144', SSDP_PORT)]
    assert 'uuid:tv::upnp:rootdevice' in parse.call_args_list[0].args[0]


def test_collection_stops_when_not_running(monkeypatch):
    service = SSDPService()
    service._running = False
    select = Mock()
    monkeypatch.setattr(ssdp.select, 'select', select)
    parse = Mock()
    monkeypatch.setattr(service, '_parse_response', parse)

    service._collect_search_responses([Mock()], 1.0)

    select.assert_not_called()
    parse.assert_not_called()


def test_own_device_is_not_listed(monkeypatch):
    # 自己的监听可能回应自己发出的搜索
    service = SSDPService()
    service._usn = OWN_USN
    own = 'http://192.168.3.20:8080/description.xml'
    monkeypatch.setattr(ssdp.requests, 'get', Mock(
        return_value=Mock(text=DESCRIPTION.format(udn=OWN_USN), apparent_encoding='utf-8')))

    service._parse_response(*response(own, OWN_USN, '192.168.3.20'))
    service._fetch_device_from_notify(own, '192.168.3.20')

    assert service.get_devices() == []


def test_other_device_is_still_listed(monkeypatch):
    service = SSDPService()
    service._usn = OWN_USN
    tv = 'http://192.168.3.205:9197/dmr'
    monkeypatch.setattr(ssdp.requests, 'get', Mock(
        return_value=Mock(text=DESCRIPTION.format(udn=TV_USN), apparent_encoding='utf-8')))

    service._parse_response(*response(tv, TV_USN, '192.168.3.205'))

    device, = service.get_devices()
    assert (device.id, device.ip, device.port) == (TV_USN, '192.168.3.205', 9197)
