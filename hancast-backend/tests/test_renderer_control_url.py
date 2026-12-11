from unittest import TestCase
from unittest.mock import Mock, patch

from lxml import etree

from hancast_sidecar.commands import CommandHandler
from hancast_sidecar.models.device import Device, find_avtransport_control_url
from hancast_sidecar.models.session import DeviceCastSession
from hancast_sidecar.protocol.dlna import DLNAProtocol
from hancast_sidecar.ssdp import SSDPService

SAMSUNG_DMR = "http://192.168.3.205:9197/dmr"
SAMSUNG_AVTRANSPORT = "http://192.168.3.205:9197/upnp/control/AVTransport1"
LEBO_DESCRIPTION = "http://192.168.3.205:49152/description.xml"
LEBO_AVTRANSPORT = "http://192.168.3.205:49152/_urn:schemas-upnp-org:service:AVTransport_control"

# 三星显示器的媒体渲染器：描述文档在 /dmr，不在 /description.xml
RENDERER = """<?xml version="1.0"?>
<root xmlns="urn:schemas-upnp-org:device-1-0">
  <device>
    <deviceType>urn:schemas-upnp-org:device:MediaRenderer:1</deviceType>
    <friendlyName>32" Odyssey G7</friendlyName>
    <modelName>samsung</modelName>
    <UDN>uuid:a888e130-e04e-475d-b846-6b97c49f2a2e</UDN>
    <serviceList>
      <service>
        <serviceType>urn:schemas-upnp-org:service:RenderingControl:1</serviceType>
        <controlURL>/upnp/control/RenderingControl1</controlURL>
      </service>
      <service>
        <serviceType>urn:schemas-upnp-org:service:AVTransport:1</serviceType>
        <controlURL>/upnp/control/AVTransport1</controlURL>
      </service>
    </serviceList>
  </device>
</root>"""

# 同一台显示器的屏幕镜像服务：不是 DLNA 渲染器
SCREEN_MIRRORING = """<?xml version="1.0"?>
<root xmlns="urn:schemas-upnp-org:device-1-0">
  <device>
    <deviceType>urn:samsung.com:device:ScreenMirroring:1</deviceType>
    <friendlyName>32" Odyssey G7</friendlyName>
    <UDN>uuid:3e061358-ad63-4f46-8904-bfbecb5c4957</UDN>
    <serviceList>
      <service>
        <serviceType>urn:samsung.com:service:ScreenSharingService:1</serviceType>
        <controlURL>/upnp/control/ScreenSharingService1</controlURL>
      </service>
    </serviceList>
  </device>
</root>"""

# 乐播渲染器：控制地址不带前导斜杠
LEBO = """<?xml version="1.0"?>
<root xmlns="urn:schemas-upnp-org:device-1-0">
  <device>
    <deviceType>urn:schemas-upnp-org:device:MediaRenderer:1</deviceType>
    <friendlyName>我的电视L2</friendlyName>
    <UDN>uuid:bff46607-698f-450a-d7c5-c65a018da92d</UDN>
    <serviceList>
      <service>
        <serviceType>urn:schemas-upnp-org:service:AVTransport:1</serviceType>
        <controlURL>_urn:schemas-upnp-org:service:AVTransport_control</controlURL>
      </service>
    </serviceList>
  </device>
</root>"""

# 三星对未知路径的应答：合法 XML，但没有设备描述
FAULT = """<?xml version="1.0"?>
<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/">
<s:Body><s:Fault><faultcode>s:Client</faultcode><faultstring>UPnPError</faultstring>
<detail><UPnPError xmlns="urn:schemas-upnp-org:control-1-0">
<errorCode>402</errorCode><errorDescription>Invalid Args</errorDescription>
</UPnPError></detail></s:Fault></s:Body></s:Envelope>"""


def response(text, status_code=200):
    resp = Mock()
    resp.text = text
    resp.content = text.encode("utf-8")
    resp.status_code = status_code
    resp.apparent_encoding = "utf-8"
    return resp


def msearch(location, usn):
    return "\r\n".join([
        "HTTP/1.1 200 OK",
        "CACHE-CONTROL: max-age=1800",
        f"LOCATION: {location}",
        "SERVER: Samsung-Linux/4.1, UPnP/1.0, Samsung_UPnP_SDK/1.0",
        f"USN: {usn}",
        "", "",
    ])


class TestControlUrlFromDescription(TestCase):
    def parse(self, xml):
        return etree.fromstring(xml.encode("utf-8"))

    def test_relative_control_url_follows_description_location(self):
        url = find_avtransport_control_url(self.parse(RENDERER), SAMSUNG_DMR)
        self.assertEqual(url, SAMSUNG_AVTRANSPORT)

    def test_control_url_without_leading_slash(self):
        url = find_avtransport_control_url(self.parse(LEBO), LEBO_DESCRIPTION)
        self.assertEqual(url, LEBO_AVTRANSPORT)

    def test_absolute_control_url_is_kept(self):
        xml = RENDERER.replace("/upnp/control/AVTransport1", SAMSUNG_AVTRANSPORT)
        url = find_avtransport_control_url(self.parse(xml), SAMSUNG_DMR)
        self.assertEqual(url, SAMSUNG_AVTRANSPORT)

    def test_namespace_is_ignored(self):
        for declaration in ('xmlns="urn:schemas-upnp-org:device-1-1"', ""):
            xml = LEBO.replace('xmlns="urn:schemas-upnp-org:device-1-0"', declaration)
            url = find_avtransport_control_url(self.parse(xml), LEBO_DESCRIPTION)
            self.assertEqual(url, LEBO_AVTRANSPORT, declaration)

    def test_device_without_avtransport_has_no_control_url(self):
        location = "http://192.168.3.205:9119/screen_sharing"
        self.assertIsNone(find_avtransport_control_url(self.parse(SCREEN_MIRRORING), location))


class TestDiscovery(TestCase):
    def setUp(self):
        self.ssdp = SSDPService()
        patcher = patch("hancast_sidecar.ssdp.requests.get")
        self.get = patcher.start()
        self.addCleanup(patcher.stop)

    def test_msearch_response_uses_advertised_location(self):
        self.get.return_value = response(RENDERER)

        self.ssdp._parse_response(
            msearch(SAMSUNG_DMR, "uuid:a888e130-e04e-475d-b846-6b97c49f2a2e::upnp:rootdevice"),
            ("192.168.3.205", 1900))

        self.get.assert_called_once_with(SAMSUNG_DMR, timeout=5)
        device, = self.ssdp.get_devices()
        self.assertEqual(device.id, "uuid:a888e130-e04e-475d-b846-6b97c49f2a2e")
        self.assertEqual((device.port, device.device_type), (9197, "tv"))
        self.assertEqual(device.location, SAMSUNG_DMR)
        self.assertEqual(device.control_url, SAMSUNG_AVTRANSPORT)

    def test_notify_uses_advertised_location(self):
        self.get.return_value = response(RENDERER)

        self.ssdp._fetch_device_from_notify(SAMSUNG_DMR, "192.168.3.205")

        device, = self.ssdp.get_devices()
        self.assertEqual(device.location, SAMSUNG_DMR)
        self.assertEqual(device.control_url, SAMSUNG_AVTRANSPORT)

    def test_device_without_avtransport_is_not_listed(self):
        self.get.return_value = response(SCREEN_MIRRORING)

        self.ssdp._parse_response(
            msearch("http://192.168.3.205:9119/screen_sharing",
                    "uuid:3e061358-ad63-4f46-8904-bfbecb5c4957::upnp:rootdevice"),
            ("192.168.3.205", 1900))

        self.assertEqual(self.ssdp.get_devices(), [])

    def test_error_document_is_not_listed(self):
        self.get.return_value = response(FAULT, status_code=400)

        self.ssdp._parse_response(
            msearch(LEBO_DESCRIPTION, "uuid:a888e130-e04e-475d-b846-6b97c49f2a2e::upnp:rootdevice"),
            ("192.168.3.205", 1900))

        self.assertEqual(self.ssdp.get_devices(), [])


class TestControlUrlResolution(TestCase):
    def setUp(self):
        patcher = patch("hancast_sidecar.protocol.dlna.requests.get")
        self.get = patcher.start()
        self.addCleanup(patcher.stop)

    def device(self, **kwargs):
        fields = dict(id="uuid:a888e130-e04e-475d-b846-6b97c49f2a2e", name='32" Odyssey G7',
                      device_type="tv", ip="192.168.3.205", port=9197, status="online")
        fields.update(kwargs)
        return Device(**fields)

    def test_recorded_control_url_needs_no_request(self):
        protocol = DLNAProtocol()
        protocol.set_device(self.device(control_url=SAMSUNG_AVTRANSPORT))

        self.assertTrue(protocol.has_control_url())
        self.assertEqual(protocol._control_url, SAMSUNG_AVTRANSPORT)
        self.get.assert_not_called()

    def test_advertised_location_is_requested(self):
        self.get.return_value = response(RENDERER)
        protocol = DLNAProtocol()
        protocol.set_device(self.device(location=SAMSUNG_DMR))

        self.get.assert_called_once_with(SAMSUNG_DMR, timeout=5)
        self.assertEqual(protocol._control_url, SAMSUNG_AVTRANSPORT)

    def test_device_without_location_keeps_legacy_path(self):
        self.get.return_value = response(LEBO)
        protocol = DLNAProtocol()
        protocol.set_device(self.device(port=49152))

        self.get.assert_called_once_with(LEBO_DESCRIPTION, timeout=5)
        self.assertEqual(protocol._control_url, LEBO_AVTRANSPORT)

    def test_error_document_leaves_no_control_url(self):
        self.get.return_value = response(FAULT, status_code=400)
        protocol = DLNAProtocol()
        protocol.set_device(self.device())

        self.assertFalse(protocol.has_control_url())

    def test_session_is_not_created_without_control_url(self):
        self.get.return_value = response(FAULT, status_code=400)
        device = self.device()

        with self.assertRaises(RuntimeError):
            DeviceCastSession(device, Mock())

        handler = Mock()
        handler.device_sessions = {}
        handler.ssdp.get_device.return_value = device
        with self.assertRaises(RuntimeError):
            CommandHandler._get_or_create_session(handler, device.id)
        self.assertEqual(handler.device_sessions, {})

    def test_session_is_created_with_recorded_control_url(self):
        session = DeviceCastSession(self.device(control_url=SAMSUNG_AVTRANSPORT), Mock())

        self.assertEqual(session.protocol._control_url, SAMSUNG_AVTRANSPORT)
        self.get.assert_not_called()
